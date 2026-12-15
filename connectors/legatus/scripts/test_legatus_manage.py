import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, call, patch

from test_legatus_host import Isolated, fixture
import legatus
from legatuslib import config, host, identity, layout, manage, release
from legatuslib.connector import store


class Releases(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "staged"
        self.repo.mkdir()
        self.git("init", "-q")
        for component in release.COMPONENTS:
            (self.repo / "connectors" / component / "scripts").mkdir(parents=True)
        manager = self.repo / release.MANAGER_FILE
        manager.parent.mkdir()
        manager.write_text("# test release manager\n", encoding="utf-8")
        (self.repo / release.PROTOCOL_FILE).write_bytes(b"1\n")
        self.v1 = self.tag("v1")
        self.v2 = self.tag("v2")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@lyra.invalid", *args], text=True).strip()

    def tag(self, tag):
        for component, file in (("legatus", "legatus.py"), ("lyra-link", "lyra_link.py")):
            script = self.repo / "connectors" / component / "scripts" / file
            script.write_text(f"print('{tag}')\n", encoding="utf-8")
        self.git("add", "connectors")
        self.git("commit", "-qm", tag)
        self.git("tag", tag)
        return self.git("rev-parse", tag + "^{tree}")

    def launch(self):
        return subprocess.check_output([sys.executable, "-B", str(self.state / "legatus.py")], text=True).strip()

    def install(self):
        self.cli("install", "--from", str(self.repo), "--tag", "v1", "--tree", self.v1)

    def stage_host_sources(self):
        scripts = Path(legatus.__file__).parent
        staged = self.repo / "connectors"
        for component, library in (("legatus", "legatuslib"), ("lyra-link", "lyralib")):
            source = scripts.parents[1] / component / "scripts" / library
            shutil.copytree(source, staged / component / "scripts" / library,
                            dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copyfile(scripts / "legatus.py", staged / "legatus/scripts/legatus.py")
        shutil.copyfile(scripts.parent / "RELEASE_PROTOCOL", staged / "legatus/RELEASE_PROTOCOL")
        return staged / "legatus"

    def test_launcher_versions_roundtrip_through_the_stable_path(self):
        staged = self.stage_host_sources()
        scripts = staged / "scripts"
        operator = scripts / "legatus.py"
        manager = scripts / "legatuslib/release.py"
        current_manager = manager.read_bytes()
        manager.write_text(manager.read_text(encoding="utf-8").replace(
            "# legatus-managed-launcher\n", "# legatus-managed-launcher\n# old fixture launcher\n", 1), encoding="utf-8")
        log = self.root / "restart.log"
        (scripts / "legatuslib/service.py").write_text(
            "def restart():\n    with open(" + repr(str(log)) + ", 'a') as out: out.write('restart\\n')\n", encoding="utf-8")

        def tag_current(tag):
            self.git("add", "connectors")
            self.git("commit", "-qm", tag)
            self.git("tag", tag)
            return self.git("rev-parse", tag + "^{tree}")

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        old = tag_current("old-host")
        subprocess.run([sys.executable, "-B", str(operator), "install", "--from", str(self.repo), "--tag", "old-host",
                        "--tree", old], capture_output=True, check=True, creationflags=flags)
        launcher = self.state / "legatus.py"
        self.assertIn(b"old fixture launcher", launcher.read_bytes())
        manager.write_bytes(current_manager)
        new = tag_current("new-host")
        self.definition["server"] = "http://127.0.0.1:9"
        self.save_config()
        directory = config.private_directory(self.state / "sessions/agy-test")
        identity.private_json(directory / "credentials.json", {"server": self.definition["server"], "token": "fixture"})
        serving = None

        def stop_serving():
            if serving is not None and serving.poll() is None:
                try:
                    host.request(self.state, "stop")
                    serving.wait(timeout=10)
                finally:
                    if serving.poll() is None:
                        serving.kill()
                        serving.wait(timeout=10)

        try:
            for count, args in enumerate((["--from", str(self.repo), "--tag", "new-host", "--tree", new],
                                          ["--rollback"]), start=1):
                with subprocess.Popen([sys.executable, "-B", str(launcher), "upgrade", *args], stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, creationflags=flags) as switching:
                    deadline = time.monotonic() + 20
                    while switching.poll() is None and time.monotonic() < deadline:
                        if log.is_file() and len(log.read_text().splitlines()) == count:
                            break
                        time.sleep(0.05)
                    self.assertTrue(log.is_file() and len(log.read_text().splitlines()) == count)
                    stop_serving()
                    serving = subprocess.Popen([sys.executable, "-B", str(launcher), "run"], stdin=subprocess.DEVNULL,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                    _, errors = switching.communicate(timeout=40)
                    self.assertEqual(switching.returncode, 0, errors)
                pins = release.read_pointers(self.state)
                self.assertNotIn("before_restart", pins)
                self.assertEqual(pins["active"]["tree"], new if count == 1 else old)
                self.assertEqual(host.request(self.state, "identify"), {
                    "ok": True, "activation": pins["activation"], "tree": pins["active"]["tree"], "pid": serving.pid})
            self.assertEqual(log.read_text().splitlines(), ["restart", "restart"])
            self.assertEqual(launcher.read_bytes(), release.LAUNCHER.encode())
        finally:
            stop_serving()

    def test_incompatible_tags_are_refused_before_export_or_recovery(self):
        self.install()
        # Leave a valid pending upgrade. An incompatible request must not even
        # complete the previous restart as a side effect of checking its tag.
        with self.assertRaises(KeyboardInterrupt):
            release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2,
                           restart=Mock(side_effect=KeyboardInterrupt))
        pointers = self.state / "release/active.json"
        launcher = self.state / "legatus.py"
        saved = (pointers.read_bytes(), launcher.read_bytes())
        manager = self.repo / release.MANAGER_FILE
        protocol = self.repo / release.PROTOCOL_FILE
        for tag, has_manager, value in (("wave1", False, None), ("pre-identify", True, None),
                                        ("protocol-zero", True, b"0\n"), ("two-lines", True, b"1\n2\n")):
            if has_manager:
                manager.write_bytes(b"# pre-identify manager\n")
            else:
                manager.unlink(missing_ok=True)
            if value is None:
                protocol.unlink(missing_ok=True)
            else:
                protocol.write_bytes(value)
            tree = self.tag(tag)
            for upgrade in (False, True):
                restart = Mock()
                with patch.object(release, "export_connectors") as export, self.assertRaisesRegex(ValueError, tag):
                    release.change(self.state, upgrade=upgrade, source=self.repo, tag=tag, tree=tree, restart=restart)
                restart.assert_not_called()
                export.assert_not_called()
                self.assertFalse((self.state / "release" / tag).exists())
                self.assertEqual((pointers.read_bytes(), launcher.read_bytes()), saved)

    def test_unknown_or_redirected_launcher_refused_before_staging(self):
        self.install()
        launcher = self.state / "legatus.py"
        state = self.state / "release/active.json"
        original = state.read_bytes()
        def refused():
            restart = Mock()
            with self.assertRaises(ValueError):
                release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2, restart=restart)
            restart.assert_not_called()
            self.assertEqual(state.read_bytes(), original)
            self.assertFalse((self.state / "release/v2").exists())

        launcher.write_bytes(b"# other operator script\n")
        refused()
        self.assertEqual(launcher.read_bytes(), b"# other operator script\n")
        target = launcher.with_name("other.py")
        launcher.rename(target)
        target.write_bytes(release.LAUNCHER.encode())
        try:
            launcher.symlink_to(target)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symbolic-link privilege unavailable")
            raise
        refused()
        self.assertTrue(launcher.is_symlink())
        self.assertEqual(target.read_bytes(), release.LAUNCHER.encode())

    def test_pins_activation_restart_rollback_and_idempotence(self):
        self.install()
        self.install()
        self.assertEqual(self.launch(), "v1")
        self.assertEqual(release.verify_active(self.state)["lyra_link_tree"],
                         self.git("rev-parse", "v1:connectors/lyra-link"))
        restart = Mock()
        with self.assertRaisesRegex(ValueError, "published pin"):
            release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v1, restart=restart)
        self.assertEqual(self.launch(), "v1")
        restart.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "service failed"):
            release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2,
                           restart=Mock(side_effect=RuntimeError("service failed")))
        self.assertEqual(self.launch(), "v1")
        release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2, restart=restart)
        self.assertEqual(self.launch(), "v2")
        release.change(self.state, upgrade=True, rollback=True, restart=restart)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual(self.launch(), "v1")

    def test_modified_installed_trees_are_rejected(self):
        self.install()
        base = self.state / "release/v1/connectors"
        for component, filename in (("lyra-link", "lyra_link.py"), ("legatus", "legatus.py")):
            script = base / component / "scripts" / filename
            before = script.read_bytes()
            script.chmod(0o600)
            script.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "tree mismatch"):
                release.verify_active(self.state)
            script.write_bytes(before)
            script.chmod(0o444)

    def test_interrupted_upgrade_retries_the_restart(self):
        self.install()
        with self.assertRaises(KeyboardInterrupt):
            release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2,
                           restart=Mock(side_effect=KeyboardInterrupt))
        self.assertIn("before_restart", release.read_pointers(self.state))
        restarted = Mock()
        release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2, restart=restarted)
        restarted.assert_called_once_with()
        self.assertNotIn("before_restart", release.read_pointers(self.state))
        self.assertEqual(self.launch(), "v2")

    def test_stale_receipt_with_a_live_unrelated_pid_restarts_once(self):
        self.install()
        def started():
            pending = release.read_pointers(self.state)
            identity.private_json(self.state / "serving.json", {
                "activation": pending["activation"], "tree": self.v2, "pid": os.getpid()
            })
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2, restart=started)
        pending = release.read_pointers(self.state)
        self.assertFalse(release.is_serving(self.state, pending))
        restart = Mock()
        release.change(self.state, upgrade=True, source=self.repo, tag="v2", tree=self.v2, restart=restart)
        restart.assert_called_once_with()
        final = release.read_pointers(self.state)
        self.assertEqual(final["activation"], pending["activation"])
        self.assertNotIn("before_restart", final)
        self.assertEqual(self.launch(), "v2")

    def test_retry_identifies_the_running_host_even_after_the_pointer_changes(self):
        self.stage_host_sources()
        self.git("add", "connectors")
        self.git("commit", "-qm", "installed host")
        self.git("tag", "host-a")
        self.install()
        tree = self.git("rev-parse", "host-a^{tree}")
        self.definition["server"] = "http://127.0.0.1:9"
        self.save_config()
        directory = config.private_directory(self.state / "sessions/agy-test")
        identity.private_json(directory / "credentials.json", {"server": self.definition["server"], "token": "fixture"})
        with self.assertRaises(KeyboardInterrupt):
            release.change(self.state, upgrade=True, source=self.repo, tag="host-a", tree=tree,
                           restart=Mock(side_effect=KeyboardInterrupt))
        pending_a = release.read_pointers(self.state)
        proc = subprocess.Popen([sys.executable, "-B", str(self.state / "legatus.py"), "run"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + 15
            while not release.is_serving(self.state, pending_a) and time.monotonic() < deadline:
                self.assertIsNone(proc.poll())
                time.sleep(0.05)
            instance = host.request(self.state, "identify")
            self.assertEqual(instance, {"ok": True, "pid": proc.pid, "activation": pending_a["activation"], "tree": tree})
            restart = Mock()
            release.change(self.state, upgrade=True, source=self.repo, tag="host-a", tree=tree, restart=restart)
            restart.assert_not_called()
            with self.assertRaises(KeyboardInterrupt):
                release.change(self.state, upgrade=True, rollback=True, restart=Mock(side_effect=KeyboardInterrupt))
            pending_b = release.read_pointers(self.state)
            identity.private_json(self.state / "serving.json", {"pid": proc.pid, "activation": pending_b["activation"],
                                                                "tree": pending_b["active"]["tree"]})
            self.assertEqual(host.request(self.state, "identify"), instance)
            self.assertFalse(release.is_serving(self.state, pending_b))
            release.change(self.state, upgrade=True, rollback=True, restart=restart)
            restart.assert_called_once_with()
        finally:
            if proc.poll() is None:
                try:
                    host.request(self.state, "stop")
                    proc.wait(timeout=10)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=10)

    def test_finish_restart_recovers_original_even_when_dying_predecessor_still_serves(self):
        self.install()
        original = release.read_pointers(self.state)
        v2_pin = release.stage(self.repo, "v2", self.v2, self.state / "release")
        pending = {
            "active": v2_pin,
            "previous": original["active"],
            "activation": "act-v2",
            "before_restart": original,
            "rolling_back": False,
            "was_serving": True,
        }

        # Default restart=None path: dying predecessor still answers is_serving(root, original) == True,
        # yet recovery restart_service(root, original, ...) MUST still run.
        release.write_pointers(self.state, pending)
        err37 = subprocess.CalledProcessError(37, ["launchctl", "bootstrap"])
        with patch.object(release, "is_serving", side_effect=lambda _root, ptrs: ptrs == original), \
                patch.object(release, "restart_service", side_effect=[err37, None]) as rec:
            with self.assertRaises(subprocess.CalledProcessError):
                release.finish_restart(self.state, pending, None, service_name="org.lyra.legatus.alt")
        self.assertEqual(rec.call_args_list, [
            call(self.state, pending, service_name="org.lyra.legatus.alt", systemd_scope="user"),
            call(self.state, original, service_name="org.lyra.legatus.alt", systemd_scope="user"),
        ])
        self.assertEqual(release.read_pointers(self.state), original)

        # Custom restart callback path preserves second callback semantics even when is_serving returns True.
        release.write_pointers(self.state, pending)
        custom_restart = Mock(side_effect=[RuntimeError("mid-teardown"), None])
        with patch.object(release, "is_serving", side_effect=lambda _root, ptrs: ptrs == original):
            with self.assertRaisesRegex(RuntimeError, "mid-teardown"):
                release.finish_restart(self.state, pending, custom_restart)
        self.assertEqual(custom_restart.call_count, 2)
        self.assertEqual(release.read_pointers(self.state), original)

        # When recovery also fails, ValueError chains back to the initial restart error.
        release.write_pointers(self.state, pending)
        with patch.object(release, "is_serving", side_effect=lambda _root, ptrs: ptrs == original), \
                patch.object(release, "restart_service", side_effect=[err37, TimeoutError("stuck")]):
            with self.assertRaisesRegex(ValueError, "previous pointer restored, recovery failed") as ctx:
                release.finish_restart(self.state, pending, None)
        self.assertIs(ctx.exception.__cause__, err37)
        self.assertEqual(release.read_pointers(self.state), original)


class Roster(Isolated, unittest.TestCase):
    def test_empty_roster_can_be_listed_but_cannot_start_a_host(self):
        self.cli("remove", "agy-test")
        self.cli("remove", "agy-test")
        self.assertEqual(self.cli("list").stdout, self.cli("status").stdout)
        self.assertIn("no configured sessions", self.cli("run", "--once", check=False).stderr)
        with patch.object(config, "load", side_effect=AssertionError("control read the roster")), \
             patch.object(host, "request", return_value={"ok": True}) as control:
            self.assertEqual(legatus.main(["interrupt", "agy-test"]), 0)
            self.assertEqual(legatus.main(["stop"]), 0)
        self.assertEqual(control.call_args_list, [call(self.state, "interrupt", "agy-test"), call(self.state, "stop", None)])

    def test_list_uses_the_status_table(self):
        self.assertEqual(self.cli("list").stdout, self.cli("status").stdout)
        self.assertIn("agy-test", self.cli("list").stdout)

    def test_failed_roster_write_does_not_publish_new_session(self):
        import argparse
        args = argparse.Namespace(command="add", handle="new", provider=None, server=None, source=None,
                                  workspace=str(self.workspace), ca_bundle=None)
        original = self.cfg.read_bytes()
        with patch.object(manage, "save", side_effect=OSError("full disk")), self.assertRaises(OSError):
            manage.run(args)
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse((self.state / "sessions/new").exists())

    def test_add_remove_readd_and_confirmed_purge_keep_workspace(self):
        cfg = self.cfg
        self.cli("add", "another", "--workspace", str(self.workspace))
        snapshot = cfg.read_bytes()
        self.cli("add", "another", "--workspace", str(self.workspace))
        self.assertEqual(snapshot, cfg.read_bytes())
        config.check_private(cfg)
        data = self.state / "sessions/another"
        store.write_json(data / "ledger.json", {"history": 1})
        self.cli("remove", "another")
        self.cli("remove", "another")
        self.assertTrue((data / "ledger.json").exists())
        self.cli("add", "another", "--workspace", str(self.workspace))
        self.assertEqual(store.read_json(data / "ledger.json"), {"history": 1})
        self.assertNotEqual(self.cli("remove", "another", "--purge", check=False).returncode, 0)
        with host.exclusive(self.state / "host.lock"):
            self.assertNotEqual(self.cli("remove", "another", "--purge", "--confirm", "another", check=False).returncode, 0)
        self.assertEqual(cfg.read_bytes(), snapshot)
        self.cli("remove", "another", "--purge", "--confirm", "another")
        self.cli("remove", "another", "--purge", "--confirm", "another")
        self.assertFalse(data.exists())
        self.assertTrue(self.workspace.is_dir())
        self.assertEqual([r["handle"] for r in json.loads(cfg.read_bytes())["sessions"]], ["agy-test"])

    def test_bootstrap_first_and_remove_last(self):
        self.cfg.unlink()
        self.cli("add", "first", "--server", self.definition["server"])
        root, rows = config.load()
        workspace = rows["first"]["workspace"]
        self.assertTrue((workspace / ".git").exists())
        self.cli("remove", "first", "--purge", "--confirm", "first")
        self.assertEqual(config.load(allow_empty=True), (root, {}))
        self.assertIn("no configured sessions", self.cli("run", "--once", check=False).stderr)
        self.cli("add", "first")
        self.assertIn("first", config.load()[1])
        self.assertTrue(workspace.is_dir())

    def test_bootstrap_and_readd_synced_workspace(self):
        self.cfg.unlink()
        synced_ws = self.root / "Dropbox" / "team-workspace"
        synced_ws.mkdir(parents=True)
        other_ws = self.root / "Dropbox" / "other-workspace"
        other_ws.mkdir(parents=True)

        self.cli("add", "first", "--server", self.definition["server"], "--workspace", str(synced_ws))
        root, rows = config.load()
        self.assertEqual(root, self.state)
        self.assertEqual(rows["first"]["workspace"], synced_ws.resolve())
        self.assertEqual(config.read_host()["workspaces"], [str(synced_ws.resolve())])

        self.cli("add", "first", "--workspace", str(synced_ws / "."))

        diff = self.cli("add", "first", "--workspace", str(other_ws), check=False)
        self.assertNotEqual(diff.returncode, 0)
        self.assertIn("different workspace", diff.stderr)

        inside_state = self.state / "nested-ws"
        inside_state.mkdir(parents=True)
        overlap = self.cli("add", "overlap", "--workspace", str(inside_state), check=False)
        self.assertNotEqual(overlap.returncode, 0)
        self.assertIn("workspace and Legatus state must be separate", overlap.stderr)

        synced_home = self.root / "Dropbox" / "synced-home"
        synced_home.mkdir()
        with patch.dict(os.environ, {"HOME": str(synced_home), "USERPROFILE": str(synced_home)}):
            default_res = self.cli("add", "default-synced", check=False)
            self.assertNotEqual(default_res.returncode, 0)
            self.assertIn("synced", default_res.stderr)

    def test_legacy_layout_moves_marker_and_refuses_two_destinations(self):
        root = config.private_directory(self.state)
        name = "agy-test"
        old = config.private_directory(root / name)
        cli = config.private_directory(root / "roots" / name)
        marker = cli / store.LEGATUS_MARKER
        identity.private_json(marker, {"handle": name})
        identity.private_json(old / "ledger.json", {"inflight": "handed"})
        identity.private_json(old / "model_control.json", {"req": {"result_path": str(old / "switch/x.json")}})
        dest = root / "sessions" / name
        config.private_directory(dest)
        with self.assertRaisesRegex(ValueError, "both old and new"):
            config.load(migrate=True)
        self.assertTrue(marker.is_file())
        dest.rmdir()
        with host.exclusive(root / "host.lock"):
            with self.assertRaisesRegex(ValueError, "lock"):
                config.load(migrate=True)
        config.load(migrate=True)
        config.load(migrate=True)
        self.assertFalse(old.exists())
        self.assertFalse(cli.exists())
        self.assertEqual(store.read_json(identity.cli_root(name) / store.LEGATUS_MARKER), {"handle": name})
        self.assertEqual(store.read_json(dest / "ledger.json"), {"inflight": "handed"})
        self.assertEqual(store.read_json(dest / "model_control.json")["req"]["result_path"], str(dest / "switch/x.json"))

    def test_legacy_state_with_reserved_name_is_left_in_place(self):
        root = config.private_directory(self.state)
        old = config.private_directory(root / "sessions")
        identity.private_json(old / "ledger.json", {"kept": True})
        with self.assertRaisesRegex(ValueError, "reserved Legatus session handle: sessions"):
            config.load(migrate=True)
        self.assertEqual(store.read_json(old / "ledger.json"), {"kept": True})
        self.assertFalse((old / "sessions").exists())
        self.assertFalse((root / "host.lock").exists())

    def test_roster_and_enrollment_refuse_reserved_handles(self):
        original = self.cfg.read_bytes()
        row = self.definition["sessions"][0]
        for name in ("roots", "release", "sessions"):
            with self.subTest(handle=name):
                doc = {**self.definition, "sessions": [dict(row, handle="cli"), dict(row, handle=name)]}
                reason = f"reserved Legatus session handle: {name}"
                with self.assertRaisesRegex(ValueError, reason):
                    config.validate(doc)
                for command in (("add", name), ("adopt", name, "--from", str(self.root / "unused"))):
                    result = self.cli(*command, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(reason, result.stderr)
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse(self.state.exists())

    def test_only_matching_marked_cli_roots_are_migrated(self):
        root = config.private_directory(self.state)
        results = config.private_directory(root / "roots" / "switch") / "result.json"
        identity.private_json(results, {"model": "saved"})
        cli = config.private_directory(root / "roots" / "cli")
        marker = cli / store.LEGATUS_MARKER
        identity.private_json(marker, {"handle": "switch"})
        with self.assertRaisesRegex(ValueError, "CLI marker does not match cli"):
            layout.prepare(root, ["switch", "cli"], migrate=True)
        self.assertFalse((root / "sessions").exists())
        identity.private_json(marker, {"handle": "cli"})
        before = results.stat()
        self.assertEqual(layout.check(root, ["switch", "cli"]), {"cli": (None, cli)})
        layout.prepare(root, ["switch", "cli"], migrate=True)
        self.assertEqual(store.read_json(root / "sessions/cli/cli" / store.LEGATUS_MARKER), {"handle": "cli"})
        self.assertFalse((root / "sessions/switch").exists())
        self.assertEqual(store.read_json(results), {"model": "saved"})
        self.assertEqual((results.stat().st_mode, results.stat().st_mtime_ns),
                         (before.st_mode, before.st_mtime_ns))

    def test_staged_cli_collision_is_detected_before_migration(self):
        handle = "agy-test"
        root = config.private_directory(self.state)
        staged = config.private_directory(root / ".legacy-roots" / handle)
        existing = config.private_directory(root / "roots" / handle)
        for cli in (staged, existing):
            identity.private_json(cli / store.LEGATUS_MARKER, {"handle": handle})
        for operation in (lambda: layout.check(root, [handle]), lambda: layout.prepare(root, [handle], migrate=True)):
            with self.assertRaisesRegex(ValueError, "two legacy CLI roots for " + handle):
                operation()
            self.assertTrue((staged / store.LEGATUS_MARKER).is_file())
            self.assertTrue((existing / store.LEGATUS_MARKER).is_file())
            self.assertFalse((root / "sessions").exists())


class AdoptOnAdd(Isolated, fixture.ServerCase):
    def test_add_adopts_once_and_refuses_wrong_principal(self):
        who = "roster-test"
        agent = self.agent(self.owner(), who, checkin=False)
        source = config.private_directory(self.root / "external")
        identity.private_json(source / "credentials.json", {"server_url": self.base, "token": agent.token})
        original = self.cfg.read_bytes()
        wrong = self.cli("add", "wrong", "--from", str(source), "--workspace", str(self.workspace), check=False)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertNotIn(agent.token, wrong.stderr)
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse((self.state / "sessions/wrong/credentials.json").exists())
        self.assertFalse((self.state / "sessions/wrong").exists())
        for _ in range(2):
            self.cli("add", who, "--from", str(source), "--workspace", str(self.workspace))
        self.assertEqual(store.read_json(self.state / "sessions" / who / "credentials.json")["principal_id"], agent.pid)
        self.assertTrue((self.state / "sessions" / who / "cli" / store.LEGATUS_MARKER).is_file())
        self.assertTrue((source / "credentials.json").exists())

    def test_host_claude_synced_workspace_add_adopt_extra_session_and_purge(self):
        fake_home = config.private_directory(self.root / "fakehome")
        dropbox_root = self.root / "Dropbox"
        synced_ws = dropbox_root / "team-repo"
        synced_ws.mkdir(parents=True)
        local_root = self.root / "local-ws"
        local_root.mkdir()
        self.definition["teammate_policy"] = "workspace_write"
        self.definition["providers"]["claude"] = {
            "kind": "claude",
            "command": ["claude"],
            "profile": "host",
        }
        self.definition["workspaces"] = [str(dropbox_root), str(local_root)]
        self.definition["sessions"] = []
        self.save_config()

        who = "host-synced"
        agent = self.agent(self.owner(), who, checkin=False)
        source = config.private_directory(self.root / "external-host")
        identity.private_json(source / "credentials.json", {"server_url": self.base, "token": agent.token})

        with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
            self.cli("add", who, "--provider", "claude", "--from", str(source), "--workspace", str(synced_ws))
            # Re-adding the same synced workspace is idempotent; adding a second default-workspace session works even when
            # doc["workspaces"] contains the synced Dropbox root (@serg manage.py:88 tip)
            self.cli("add", who, "--provider", "claude", "--workspace", str(synced_ws))
            self.cli("add", "second-agy", "--provider", "agy")

            # Remove writes retained-workspace.json with synced path, and remove --purge still succeeds (@serg manage.py:156)
            self.cli("remove", who)
            self.assertTrue((self.state / "sessions" / who / "retained-workspace.json").is_file())
            self.cli("remove", who, "--purge", "--confirm", who)
            self.assertFalse((self.state / "sessions" / who).exists())
            self.assertTrue(synced_ws.is_dir())
