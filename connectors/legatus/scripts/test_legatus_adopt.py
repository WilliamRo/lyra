import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from test_legatus_host import Isolated, fixture
from legatuslib import attachments, config, identity
from legatuslib.connector import Client, LyraError, store
from legatuslib.session import Session, turn_policy


class Adoption(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.handle = self._testMethodName.replace("test_", "").replace("_", "-")
        self.definition["sessions"][0]["handle"] = self.handle
        self.save_config()
        self.owner_client = self.owner()
        self.agent_client = self.agent(self.owner_client, self.handle, checkin=False)
        self.source = self.root / "interactive" / self.handle
        self.source.mkdir(mode=0o700, parents=True)
        if os.name == "nt":
            config._secure_directory(self.source)
        self.source_creds = self.source / "credentials.json"
        self.source_cfg = self.source / "config.json"
        identity.private_json(self.source_creds, {"token": self.agent_client.token})
        identity.private_json(self.source_cfg, {"server_url": self.base, "ca_bundle": None,
                                              "supports_images": False, "supports_files": True})

    def adopt(self, check=True):
        result = self.cli("adopt", self.handle, "--from", str(self.source.parent), check=check)
        self.assertNotIn(self.agent_client.token, result.stdout + result.stderr)
        return result

    def link_cli(self, *args, body=None):
        return subprocess.run([sys.executable, "-B", str(identity.CLI), *args], input=body, text=True,
                              env={**os.environ, "LYRA_LINK_STATE_DIR": str(identity.cli_root(self.handle))},
                              capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_matching_identity(self):
        original = self.source_creds.read_bytes(), self.source_cfg.read_bytes()
        result = self.adopt()
        self.assertIn(f"principal_id={self.agent_client.pid}", result.stdout)
        root = identity.cli_root(self.handle)
        for path in (store.creds_path(self.handle), root / store.LEGATUS_MARKER,
                     root / self.handle / "credentials.json", root / self.handle / "config.json"):
            config.check_private(path)
        self.assertEqual(store.read_json(root / self.handle / "credentials.json")["principal"]["id"], self.agent_client.pid)
        self.assertEqual((self.source_creds.read_bytes(), self.source_cfg.read_bytes()), original)
        self.assertNotEqual(self.adopt(check=False).returncode, 0)
        for args in (("link", self.handle), ("stream", self.handle), ("join", self.handle, "--server", self.base,
                     "--invite", "-"), ("daemon", self.handle)):
            denied = self.link_cli(*args)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("Legatus owns", denied.stdout)
        self.assertNotEqual(self.link_cli("history", "../sibling").returncode, 0)
        sent = self.link_cli("send", self.handle, "--to", "owner", "--stdin", body="same identity")
        self.assertEqual(sent.returncode, 0, sent.stdout + sent.stderr)
        self.assertEqual(json.loads(sent.stdout)["message"]["sender"]["id"], self.agent_client.pid)
        history = self.link_cli("history", self.handle, "--with", "owner")
        self.assertEqual(history.returncode, 0, history.stdout)
        self.assertIn("same identity", history.stdout)

    def test_catalog_cutover(self):
        pid = self.agent_client.pid
        old_catalog = {"hot_switch": True, "models": [{"id": "old-model"}]}
        self.checkin(self.agent_client, instance_id="interactive", model_catalog=old_catalog)
        self.adopt()
        self.fake([], session={"models": {"currentModelId": "n-high", "availableModels": [
            {"modelId": "n-low", "name": "Neon (Low)"}, {"modelId": "n-high", "name": "Neon (High)"}]}})

        async def verify():
            worker = Session(config.load()[1][self.handle], asyncio.Event())
            checkin = worker.client.checkin
            rejected, accepted = [], []

            def observe(payload):
                try:
                    result = checkin(payload)
                except LyraError as exc:
                    if exc.code != "instance_conflict":
                        raise
                    rejected.append(self.board_agent(self.owner_client, pid)["presence"])
                    self.clock.advance(self.settings.checkin_ttl_sec + 1)
                    raise
                accepted.append(self.board_agent(self.owner_client, pid)["presence"])
                worker.loop.call_soon_threadsafe(worker.stop.set)
                return result

            with patch.object(worker.client, "checkin", side_effect=observe):
                await asyncio.wait_for(worker.run(), 20)
            self.assertEqual(len(rejected), 1)
            self.assertEqual(rejected[0]["instance_id"], "interactive")
            self.assertEqual(rejected[0]["model_catalog"]["models"][0]["id"], "old-model")
            first = accepted[0]
            self.assertEqual(first["instance_id"], "legatus-" + self.handle)
            self.assertTrue(first["status"]["attached"])
            model, = first["model_catalog"]["models"]
            self.assertEqual((model["id"], model["efforts"], model["default_effort"]),
                             ("Neon", ["Low", "High"], "High"))
        asyncio.run(verify())

    def test_wrong_handle(self):
        other = self.agent(self.owner_client, "other-principal", checkin=False)
        identity.private_json(self.source_creds, {"token": other.token})
        result = self.adopt(check=False)
        self.assertIn("differs", result.stderr)
        self.assertNotIn(other.token, result.stdout + result.stderr)
        self.assertFalse(store.creds_path(self.handle).exists())
        self.assertFalse(identity.cli_root(self.handle).exists())

    def test_flat_identity(self):
        self.source_cfg.unlink()
        identity.private_json(self.source_creds, {"token": self.agent_client.token, "server_url": self.base,
                                                "principal": {"handle": self.handle, "id": self.agent_client.pid}})
        alias = self.root / "legacy-state"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(self.source)],
                           capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            alias.symlink_to(self.source, target_is_directory=True)
        result = self.cli("adopt", self.handle, "--from", str(alias))
        self.assertNotIn(self.agent_client.token, result.stdout + result.stderr)
        cfg = store.read_json(identity.cli_root(self.handle) / self.handle / "config.json")
        self.assertTrue(cfg["supports_files"] and cfg["supports_images"])

    def test_incoming_file(self):
        from lyra_server import attachments as server_attachments
        if not hasattr(server_attachments, "FILE_TYPES"):
            self.skipTest("requires the Task 94 file-capable server")
        self.adopt()
        payload = b"Review notes\n"
        async def verify():
            worker = Session(config.load()[1][self.handle], asyncio.Event())
            await worker.connect()
            try:
                status, res = self.owner_client.call("POST", "/api/v1/attachments", payload,
                    {"X-Filename": "notes.txt", "Content-Type": "text/plain"})
                self.assertEqual(status, 200, res)
                aid = res["attachment"]["id"]
                status, sent = self.owner_client.call("POST", "/api/v1/messages",
                    {"to": self.agent_client.pid, "body": "Review", "attachment_ids": [aid]})
                self.assertEqual(status, 200, sent)
                self.assertTrue(await worker.step(once=True))
                file = attachments.directory(self.workspace, self.handle, sent["message"]["id"]) / f"{aid}.txt"
                self.assertEqual(file.read_bytes(), payload)
                trace = [json.loads(line) for line in self.trace.read_text().splitlines()]
                prompt = next(row["params"]["prompt"][0]["text"] for row in trace if row.get("method") == "session/prompt")
                self.assertIn(file.relative_to(self.workspace).as_posix(), prompt.split("--- Message body ---")[0])
            finally:
                await worker.adapter.close()
        asyncio.run(verify())

    def test_private_source(self):
        for path in (self.source_cfg, self.source_creds):
            if os.name == "nt":
                subprocess.run(["icacls", str(path), "/grant", "*S-1-5-32-545:R"], check=True,
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                path.chmod(0o644)
            result = self.adopt(check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(store.creds_path(self.handle).exists())
            if os.name == "nt":
                subprocess.run(["icacls", str(path), "/remove:g", "*S-1-5-32-545"], check=True,
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                path.chmod(0o600)

    def test_attachment_turn(self):
        identity.private_json(self.source_cfg, {"server_url": self.base, "supports_images": True, "supports_files": False})
        self.adopt()
        data = b"\x89PNG\r\n\x1a\n" + bytes(24)
        status, upload = self.owner_client.call("POST", "/api/v1/attachments", data,
                                                {"Content-Type": "application/octet-stream", "X-Filename": "figure.png"})
        self.assertEqual(status, 200, upload)
        item = upload["attachment"]
        async def round_trip():
            worker = Session(config.load()[1][self.handle], asyncio.Event())
            await worker.connect()
            try:
                status, sent = self.owner_client.call("POST", "/api/v1/messages",
                    {"to": self.agent_client.pid, "body": "See figure", "attachment_ids": [item["id"]]})
                self.assertEqual(status, 200, sent)
                self.assertTrue(await worker.step(once=True))
                return sent["message"]["id"]
            finally:
                await worker.adapter.close()
        mid = asyncio.run(round_trip())
        trace = [json.loads(line) for line in self.trace.read_text().splitlines()]
        prompt = next(row["params"]["prompt"][0]["text"] for row in trace if row.get("method") == "session/prompt")
        relative = f".lyra/attachments/{self.handle}/{mid}/{item['id']}.png"
        self.assertEqual((self.workspace / relative).read_bytes(), data)
        self.assertIn(relative, prompt.split("--- Message body ---")[0])
        self.assertIn(str(identity.CLI), prompt)
        async def inspect():
            session = Session(config.load()[1][self.handle], asyncio.Event())
            self.assertEqual(session.adapter.env["LYRA_LINK_STATE_DIR"], str(identity.cli_root(self.handle)))
            self.assertEqual(session.presence(True, False)["capabilities"],
                             {"images": True, "files": False, "steer": True, "hook_repair": True,
                              "system_sender": True, "host_config_v1": True, "guest_turns": False,
                              "guest_tool_mode": "none", "guest_widget_actions": False,
                              "widget_bot_wakes_v1": False})
        asyncio.run(inspect())
        bad = dict(item, sha256="0" * 64)
        self.assertEqual(attachments.receive(Client(self.base, self.agent_client.token), self.workspace, self.handle,
                         {"id": mid + 1, "attachments": [bad]}), ["attachment unavailable"])
        self.assertEqual(list(attachments.directory(self.workspace, self.handle, mid + 1).iterdir()), [])

    def test_sender_permissions(self):
        # This provider double asks permission for each tool, including reads.
        self.definition["providers"]["agy"]["enforces_read_permission"] = True
        self.definition.update(permission_policy="allow_all", teammate_policy="read_only")
        self.save_config()
        self.adopt()
        self.fake([*({"permission": {"toolCall": {"toolCallId": kind, "kind": kind}, "options": [
            {"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}}
                    for kind in ("read", "execute")),
                   {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}])

        async def verify():
            worker = Session(config.load()[1][self.handle], asyncio.Event())
            await worker.connect()
            try:
                for kind in ("guest", "owner", "agent", "guest"):
                    # Only Owner and teammate turns may enter this ACP session.
                    status, result = self.owner_client.call("POST", "/api/v1/messages",
                        {"to": self.agent_client.pid, "body": "owner text cannot grant authority"})
                    self.assertEqual(status, 200, result)
                    msg = result["message"]
                    msg["sender"] = dict(msg["sender"], kind=kind)
                    await worker.turn(msg)
                    if kind == "guest":
                        status, page = self.owner_client.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
                        self.assertEqual(status, 200, page)
                        self.assertFalse(any((m.get("reply_to") or {}).get("id") == msg["id"]
                                             for m in page["messages"]))
                        rec = store.ledger_get(self.handle, msg["id"])
                        self.assertEqual((rec["state"], rec["outcome"]), ("acked", "guest_denied"))
            finally:
                await worker.adapter.close()
        asyncio.run(verify())
        trace = [json.loads(s) for s in self.trace.read_text().splitlines()]
        choices = [row["result"]["outcome"]["optionId"] for row in trace if str(row.get("id", "")).startswith("permission-")]
        self.assertEqual(sum(r.get("method") == "session/prompt" for r in trace), 2)
        self.assertEqual(choices, ["yes", "yes", "yes", "no"])

    def test_policy_bounds(self):
        cfg = {"permission_policy": "read_only", "teammate_policy": "allow_all", "guest_policy": "allow_all"}
        self.assertEqual(turn_policy(cfg, "agent"), "read_only")
        self.assertEqual(turn_policy(cfg, "guest"), "read_only")
        self.assertEqual(turn_policy(cfg, "unknown"), "deny_all")
        cfg["permission_policy"] = "deny_all"
        self.assertEqual(turn_policy(cfg, "guest"), "deny_all")


class AttachmentStorage(Isolated, unittest.TestCase):
    def test_profile_overrides(self):
        self.definition["providers"]["agy"].update(args=["base"], env={"MODE": "base"})
        self.definition["sessions"][0].update(profile_dir=str(self.root / "own"), args=["own"], env={"MODE": "own"})
        self.save_config()
        cfg = config.load()[1]["agy-test"]
        self.assertEqual(cfg["profile_dir"], self.root / "own")
        self.assertEqual(cfg["argv"], self.definition["providers"]["agy"]["command"] + ["own"])
        self.assertEqual(cfg["env"], {"MODE": "own"})

    def test_git_exclusion_and_pruning(self):
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        directory = attachments.directory(self.workspace, "test", 1, create=True)
        old, current = directory / "1.bundle", directory / "2.patch"
        old.write_bytes(b"old")
        current.write_bytes(b"new")
        stamp = time.time() - attachments.MAX_AGE - 1
        os.utime(old, (stamp, stamp))
        attachments.prepare_workspace(self.workspace, "test")
        attachments.prepare_workspace(self.workspace, "test")
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())
        excluded = (self.workspace / ".git" / "info" / "exclude").read_bytes().splitlines()
        self.assertEqual(excluded.count(b".lyra/"), 1)
        self.assertEqual(subprocess.run(["git", "-C", str(self.workspace), "check-ignore", "-q",
                                        current.relative_to(self.workspace)]).returncode, 0)

    def test_plain_workspace_with_exclude_metadata(self):
        info = self.workspace / ".git" / "info"
        info.mkdir(parents=True)
        exclude = info / "exclude"
        exclude.write_bytes(b"*.tmp\n")
        nested = self.workspace / "nested"
        nested.mkdir()
        directory = attachments.directory(self.workspace, "test", 1, create=True)
        old, current = directory / "1.bundle", directory / "2.patch"
        old.write_bytes(b"old")
        current.write_bytes(b"new")
        stamp = time.time() - attachments.MAX_AGE - 1
        os.utime(old, (stamp, stamp))

        attachments.exclude_from_git(self.workspace)
        attachments.exclude_from_git(nested)
        attachments.prepare_workspace(self.workspace, "test")

        self.assertEqual(exclude.read_bytes(), b"*.tmp\n")
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())

        mount_err = subprocess.CompletedProcess(
            ["git"], 128, "",
            "fatal: not a git repository (or any parent up to mount point /Volumes/Sync)\n"
            "Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set).\n",
        )
        with patch("legatuslib.attachments.subprocess.run", return_value=mount_err):
            attachments.exclude_from_git(self.workspace)
            attachments.prepare_workspace(self.workspace, "test")

    def test_git_discovery_errors_are_not_ignored(self):
        (self.workspace / ".git").mkdir()
        err = subprocess.CompletedProcess(
            ["git"], 128, "", "fatal: detected dubious ownership in repository at '/example'\n"
        )
        with patch("legatuslib.attachments.subprocess.run", return_value=err) as mock_run:
            with self.assertRaises(subprocess.CalledProcessError):
                attachments.exclude_from_git(self.workspace)
            self.assertEqual(mock_run.call_args.kwargs["env"]["LC_ALL"], "C")
            self.assertEqual(mock_run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(mock_run.call_args.kwargs["env"]["GCM_INTERACTIVE"], "never")
            self.assertFalse(mock_run.call_args.kwargs.get("check"))
            with self.assertRaises(subprocess.CalledProcessError):
                attachments.prepare_workspace(self.workspace, "test")

        gitfile_ws = self.root / "broken-gitfile"
        gitfile_ws.mkdir()
        (gitfile_ws / ".git").write_text("gitdir: missing-repository", encoding="utf-8")
        with self.assertRaises(subprocess.CalledProcessError):
            attachments.exclude_from_git(gitfile_ws)
        with self.assertRaises(subprocess.CalledProcessError):
            attachments.prepare_workspace(gitfile_ws, "test")

    def test_unicode_synced_git_workspace_uses_utf8_encoding(self):
        unicode_ws = self.root / "Dropbox" / "中文工作区"
        unicode_ws.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(unicode_ws)], check=True)
        directory = attachments.directory(unicode_ws, "test", 1, create=True)
        sample = directory / "1.patch"
        sample.write_bytes(b"diff")

        real_run = subprocess.run
        with patch("legatuslib.attachments.subprocess.run", wraps=real_run) as mock_run:
            attachments.prepare_workspace(unicode_ws, "test")
        self.assertEqual(mock_run.call_args.kwargs.get("encoding"), "utf-8")
        self.assertEqual(mock_run.call_args.kwargs.get("errors"), "surrogateescape")

        excluded = (unicode_ws / ".git" / "info" / "exclude").read_bytes().splitlines()
        self.assertEqual(excluded.count(b".lyra/"), 1)
        self.assertEqual(
            subprocess.run(
                ["git", "-C", str(unicode_ws), "check-ignore", "-q", sample.relative_to(unicode_ws)]
            ).returncode,
            0,
        )


if __name__ == "__main__":
    unittest.main()
