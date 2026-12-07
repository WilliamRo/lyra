"""§19 pool cutover with throwaway profiles and a loopback Lyra server."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from legatuslib import config, identity, pool, quota
from legatuslib.connector import Client, LyraError, account

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "server" / "tests"))
import test_server as fixture


def output():
    # Redacted command.data from Task 91 #8443.
    def bucket(key, value, reset):
        return dict(id=key, remaining_fraction=value, reset_time=reset,
                    name="Weekly Limit Remaining" if key.endswith("weekly") else "Five Hour Limit Remaining")
    groups = [
        dict(name="Gemini Models", buckets=[
            bucket("gemini-weekly", 0.5255204439163208, "2026-12-08T06:04:15Z"),
            bucket("gemini-5h", 0.8148541450500488, "2026-12-04T09:04:15Z")]),
        dict(name="Claude and GPT models", buckets=[
            bucket("3p-weekly", 1, "1970-01-01T00:00:00Z"),
            bucket("3p-5h", 1, "1970-01-01T00:00:00Z")])]
    return {"command": {"data": {"groups": groups}}}


def write_account(directory, email):
    folder = directory / "antigravity-cli"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "antigravity-oauth-token").write_text(json.dumps({
        "token": {"access_token": "sensitive-fixture-access", "refresh_token": "sensitive-fixture-refresh"},
        "id_token_email": email}), encoding="utf-8")


def settings(directory, handle="alpha"):
    return dict(handle=handle, provider="agy", lyra_provider="google", profile_dir=directory,
                workspace=directory, account_report=False, server="http://127.0.0.1", quota_interval_seconds=60,
                profile_arg="--gemini-dir", quota_cmd=["fixture-quota"])


def finished(cache):
    with cache.lock:
        workers = [entry.worker for entry in cache.entries.values() if entry.worker]
    for worker in workers:
        worker.join(4)
        if worker.is_alive():
            raise AssertionError("test worker failed to finish")


class QuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = settings(self.root)
        self.now = 1000
        self.runner = Mock(return_value=[{"name": "Weekly", "remaining_pct": 80}])
        self.cache = quota.QuotaCache(runner=self.runner, clock=lambda: self.now, wall=lambda: self.now)

    def test_four_metrics_and_fallback_limits(self):
        data = output()
        metrics = quota.parse_metrics(json.dumps(data))
        self.assertEqual([(m["name"], m["group"], m["remaining_pct"], m["used_pct"]) for m in metrics], [
            ("Gemini Weekly", "Gemini", 52.6, 47.4), ("Gemini 5-hour", "Gemini", 81.5, 18.5),
            ("Claude/GPT Weekly", "Claude/GPT", 100, 0), ("Claude/GPT 5-hour", "Claude/GPT", 100, 0)])
        self.assertEqual([m.get("resets_at") for m in metrics],
                         ["2026-12-08T06:04:15Z", "2026-12-04T09:04:15Z", None, None])
        group = data["command"]["data"]["groups"][0]
        group.update(name="y" * 36, buckets=[dict(name="x" * 45, remaining_fraction=f, reset_time="")
                                              for f in [True, 2, -1, float("nan"), 0] + [0.5] * 14])
        metrics = quota.parse_metrics(json.dumps(data))
        self.assertEqual(len(metrics), 12)
        self.assertEqual(metrics[0], dict(name="x" * 40, group="y" * 32, remaining_pct=0, used_pct=100))
        with self.assertRaises(ValueError):
            quota.parse_metrics('{"command":{"data":{"groups":[]}}}')

    def test_per_provider_config_and_defaults(self):
        doc = dict(server=self.cfg["server"], workspaces=[str(self.root)],
                   providers={"agy": {"command": ["agy", "acp"]}},
                   sessions=[dict(handle="alpha", provider="agy", workspace=str(self.root))])
        parsed = config.validate(doc)["alpha"]
        self.assertFalse(parsed["account_report"])
        self.assertIsNone(parsed["quota_cmd"])
        self.assertEqual(parsed["quota_interval_seconds"], 180)
        for field, value in [("quota_cmd", "agy -p /quota"), ("quota_cmd", []),
                             ("quota_interval_seconds", 59), ("profile_env", "X=Y")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                config.validate({**doc, "providers": {"agy": {"command": ["agy"], field: value}}})
        doc["sessions"][0]["account_report"] = "false"
        with self.assertRaises(ValueError):
            config.validate(doc)

    def test_identity_priority_missing_and_no_other_provider_read(self):
        self.assertIsNone(quota.local_identity(self.cfg))
        (self.root / "google_accounts.json").write_text('{"active":" Fallback@Example.TEST "}')
        self.assertEqual(quota.local_identity(self.cfg), "fallback@example.test")
        write_account(self.root, " Main@Example.TEST ")
        self.assertEqual(quota.local_identity(self.cfg), "main@example.test")
        with patch.object(Path, "open", side_effect=AssertionError("touched profile")):
            self.assertIsNone(quota.local_identity({**self.cfg, "lyra_provider": "xai"}))
        self.assertEqual(self.cache.latest({**self.cfg, "quota_cmd": None}, None), (None, "disabled"))

    def test_quota_and_acp_use_same_configured_profile_override(self):
        declared, override = self.root / "declared", self.root / "override"
        write_account(declared, "wrong@example.test")
        write_account(override, "right@example.test")
        self.cfg.update(profile_env="FIXTURE_PROFILE", profile_arg=None, profile_dir=declared,
                        env={"FIXTURE_PROFILE": "override", "GROK_SESSION_ID": "parent-session"})
        argv, env = quota.command(self.cfg)
        self.assertEqual(argv, self.cfg["quota_cmd"])
        self.assertEqual(env["FIXTURE_PROFILE"], "override")
        self.assertNotIn("GROK_SESSION_ID", env)
        self.assertEqual(quota.local_identity(self.cfg), "right@example.test")
        self.cfg["profile_arg"] = "--gemini-dir"
        self.assertIsNone(quota.local_identity(self.cfg))

    def test_host_mode_claude_local_identity_reads_fake_home_ignoring_parent_claude_config_dir(self):
        fake_home = self.root / "fake-home"
        fake_home.mkdir()
        (fake_home / ".claude.json").write_text(json.dumps({
            "oauthAccount": {
                "accountUuid": "host-acc-uuid",
                "organizationUuid": "host-org-uuid",
                "emailAddress": "host@example.test",
                "organizationType": "claude_max",
            }
        }), encoding="utf-8")
        other_dir = self.root / "other-profile"
        other_dir.mkdir()
        (other_dir / ".claude.json").write_text(json.dumps({
            "oauthAccount": {
                "accountUuid": "wrong-acc-uuid",
                "organizationUuid": "wrong-org-uuid",
                "emailAddress": "wrong@example.test",
                "organizationType": "claude_pro",
            }
        }), encoding="utf-8")
        cfg = {
            "kind": "claude",
            "profile": "host",
            "lyra_provider": "anthropic",
            "profile_dir": None,
            "profile_arg": None,
            "profile_env": None,
            "account_report": False,
        }
        import os
        with patch.dict(os.environ, {
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
            "CLAUDE_CONFIG_DIR": str(other_dir),
        }):
            self.assertEqual(quota.local_identity(cfg), "host-acc-uuid/host-org-uuid")

    def test_command_profile_flags_environment_no_stdin_and_real_output(self):
        script = self.root / "fixture.py"
        script.write_text("import os,sys\nassert sys.argv[1:] == ['--gemini-dir', os.environ['TEST_PROFILE']]\n"
                          "assert sys.stdin.read() == ''\nprint(" + repr(json.dumps(output())) + ")")
        self.cfg.update(quota_cmd=[sys.executable, "-B", str(script)], profile_env="TEST_PROFILE")
        self.assertEqual(len(self.cache.poll(self.cfg)), 4)
        with patch.object(subprocess, "Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.communicate.side_effect = subprocess.TimeoutExpired("fixture", 30)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.cache.poll(self.cfg)
            child.communicate.assert_called_once_with(timeout=30)
            child.kill.assert_called_once_with()
            self.assertEqual(popen.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_shutdown_reaps_live_quota_process(self):
        cache = quota.QuotaCache()
        self.cfg["quota_cmd"] = [sys.executable, "-c", "import time; time.sleep(60)"]
        cache.latest(self.cfg, None)
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                with cache.lock:
                    if cache.children:
                        child = next(iter(cache.children))
                        break
                time.sleep(0.01)
            else:
                self.fail("fixture did not start")
        finally:
            cache.close()
            finished(cache)
        self.assertIsNotNone(child.poll())

    def test_deduplication_and_anonymous_profile_isolation(self):
        rows = [settings(self.root / str(i), f"h{i}") for i in range(5)]
        for row, email in zip(rows, ["a", "a", "b"]):
            write_account(row["profile_dir"], email)
        for row in rows * 2:
            self.cache.latest(row, quota.local_identity(row))
        finished(self.cache)
        self.assertEqual(self.runner.call_count, 4)
        for row in rows:
            self.assertIsNotNone(self.cache.latest(row, quota.local_identity(row))[0])
        self.now += 60
        for row in rows:
            self.cache.latest(row, quota.local_identity(row))
        finished(self.cache)
        self.assertEqual(self.runner.call_count, 8)

    def test_inflight_switch_discards_and_rekeys(self):
        started, release = threading.Event(), threading.Event()
        def blocked(cfg):
            started.set()
            release.wait(4)
            return [{"name": "account A"}]
        self.runner.side_effect = blocked
        write_account(self.root, "a")
        self.assertIsNone(self.cache.latest(self.cfg, "a")[0])
        self.assertTrue(started.wait(2))
        write_account(self.root, "b")
        with self.assertLogs("legatuslib.quota", "WARNING"):
            release.set()
            finished(self.cache)
        self.runner.side_effect = None
        self.assertIsNone(self.cache.latest(self.cfg, "b")[0])
        finished(self.cache)
        self.assertEqual(self.cache.latest(self.cfg, "b")[0].metrics, self.runner.return_value)
        write_account(self.root, "a")
        self.assertIsNone(self.cache.latest(self.cfg, "a")[0])

    def test_grace_counts_from_poll_and_failures_do_not_leak_output(self):
        self.cache.latest(self.cfg, None)
        finished(self.cache)
        original = self.cache.latest(self.cfg, None)[0]
        with self.assertLogs("legatuslib.quota", "WARNING") as logs:
            for delta, failure in [(60, subprocess.TimeoutExpired("sensitive-command", 30)),
                                   (120, subprocess.CalledProcessError(1, "sensitive-command")),
                                   (599, ValueError("sensitive-output"))]:
                self.now = 1000 + delta
                self.runner.side_effect = failure
                self.assertIs(self.cache.latest(self.cfg, None)[0], original)
                finished(self.cache)
        self.assertNotIn("sensitive", str(logs.output))
        self.assertIn("timeout", str(logs.output))
        self.assertIn("nonzero exit", str(logs.output))
        self.now = 1600
        self.assertIsNone(self.cache.latest(self.cfg, None)[0])

    def test_old_server_and_ambiguous_first_post_fail_closed_after_restart(self):
        write_account(self.root, "test@example.test")
        creds = {"server": self.cfg["server"], "account_secret": "ab" * 32}
        self.cfg.update(account_report=True, quota_cmd=None)
        client = Mock()
        client.checkin.return_value = {}
        client.me.return_value = {"principal": {"handle": "alpha"}}
        reporting = pool.PoolReporting(self.cfg, self.root, creds, self.cache)
        payload = {}
        reporting.exchange(client, payload)
        self.assertNotIn("account", payload)
        client.me.return_value["principal"]["pool_id"] = 2
        client.checkin.side_effect = LyraError(0, "unreachable")
        with self.assertRaises(LyraError):
            reporting.exchange(client, {})
        self.assertEqual(pool.binding(reporting.path)["phase"], "pending")
        client.checkin.side_effect = None
        client.me.return_value["principal"]["pool_id"] = 3
        self.cfg["account_report"] = False
        restart = pool.PoolReporting(self.cfg, self.root, creds, self.cache)
        payload = {}
        restart.exchange(client, payload)
        self.assertNotIn("account", payload)
        self.assertTrue(restart.view["coverage_gap"])
        self.assertEqual(pool.binding(restart.path)["phase"], "moved")


class ReportingTests(fixture.ServerCase):
    def test_cold_start_verification_move_and_cross_host_recovery(self):
        owner = self.owner()
        first = self.agent(owner, "quota-first", checkin=False)
        second = self.agent(owner, "quota-second", checkin=False)
        replacement = self.agent(owner, "quota-replacement", checkin=False)
        first_pool = self.seed_legacy_pool("google", "First", reporter_principal_id=first.pid, member_pids=[first.pid])
        old_pool = self.seed_legacy_pool("google", "Second", reporter_principal_id=second.pid,
                                         member_pids=[second.pid, replacement.pid])
        with tempfile.TemporaryDirectory() as tmp:
            runner = Mock(return_value=[dict(name="Weekly", remaining_pct=88)])
            cache = quota.QuotaCache(runner=runner, clock=self.clock, wall=self.clock)
            def setup(agent, shared):
                directory = Path(tmp) / agent.handle
                row = settings(directory, agent.handle)
                row["server"] = self.base
                write_account(directory, " Same@Example.TEST ")
                creds = {"server": self.base, "token": agent.token}
                identity.private_json(directory / "credentials.json", creds)
                client = Client(self.base, agent.token)
                reporting = pool.PoolReporting(row, directory, creds, shared)
                return reporting, client
            a, az = setup(first, cache)
            b, bz = setup(second, cache)
            other_cache = quota.QuotaCache(runner=runner, clock=self.clock, wall=self.clock)
            other, oz = setup(replacement, other_cache)
            sent = []
            def beat(reporting, client, status=None):
                payload = dict(provider="google", connector="legatus", instance_id=reporting.handle,
                               status=status or {"attached": True})
                answer = reporting.exchange(client, payload)
                sent.append(dict(payload))
                return answer
            beat(a, az)
            finished(cache)
            self.assertNotIn("account", sent[-1])
            self.assertEqual(beat(a, az)["usage_pool_id"], first_pool)
            self.assertTrue(a.view["accepted_usage"])
            self.assertNotIn("account", sent[-1])
            a.cfg["account_report"] = True
            key = account.compute_key(first.account_secret, "google", "same@example.test")
            for status in ({"attached": True}, {"gate": "draining"}, {"attached": False}):
                beat(a, az, status)
                self.assertEqual(sent[-1]["account"], {"provider": "google", "key": key})
                self.assertEqual(a.view["verified_key_prefix"], key[:8])
            self.assertEqual(runner.call_count, 1)
            # Second handle shares the cache but not the first handle's verification.
            beat(b, bz)
            self.assertEqual(b.view["usage_pool_id"], old_pool)
            b.cfg["account_report"] = True
            beat(b, bz)
            self.assertEqual((b.view["old_pool"], b.view["moved_to"]), (old_pool, first_pool))
            self.assertTrue(b.view["coverage_gap"])
            self.assertNotIn("verified_key_prefix", b.view)
            self.assertIn("owner must restore", pool.diagnostic(b.view))
            def restart(reporting):
                directory = reporting.cfg["profile_dir"]
                creds = json.loads((directory / "credentials.json").read_text())
                return pool.PoolReporting(reporting.cfg, directory, creds, reporting.cache)
            b = restart(b)
            beat(b, bz)
            self.assertNotIn("account", sent[-1])
            self.assertFalse(b.view["accepted_usage"])
            # A sidecar on the replacement is insufficient. Its own native measurement restores coverage.
            self.checkin(replacement, instance_id=replacement.handle, connector="legatus",
                         usage={"metrics": runner.return_value})
            beat(b, bz)
            self.assertTrue(b.view["coverage_gap"])
            beat(other, oz)
            finished(other_cache)
            self.assertEqual(beat(other, oz)["usage_pool_id"], old_pool)
            beat(b, bz)
            self.assertFalse(b.view["coverage_gap"])
            self.clock.advance(601)
            self.checkin(replacement, instance_id=replacement.handle, connector="legatus",
                         usage={"metrics": runner.return_value})
            beat(b, bz)
            self.assertTrue(b.view["coverage_gap"])
            # Simulate the owner restoring the original membership. Reporting stays latched off.
            finished(cache)
            with self.app.db.tx() as c:
                c.execute("UPDATE principals SET pool_id=? WHERE id=?", (old_pool, second.pid))
            self.api(owner, "PATCH", f"admin/pools/{old_pool}", {"reporter_principal_id": second.pid})
            self.assertEqual(beat(b, bz)["usage_pool_id"], old_pool)
            self.assertNotIn("account", sent[-1])
            self.assertFalse(b.view["coverage_gap"])
            write_account(a.cfg["profile_dir"], "new@example.test")
            beat(a, az)
            self.assertNotIn("account", sent[-1])
            self.assertNotIn("usage", sent[-1])
            finished(cache)
            beat(a, az)
            self.assertEqual(a.view["account"], "identity changed")
            for field in ("usage", "native_sample_at", "native_sample_age_seconds"):
                self.assertNotIn(field, sent[-1])
            (a.cfg["profile_dir"] / "antigravity-cli" / "antigravity-oauth-token").unlink()
            beat(a, az)
            self.assertIn("no readable account email", pool.diagnostic(a.view))
            finished(cache)
            rendered = json.dumps([a.view, b.view, pool.diagnostic(a.view), pool.diagnostic(b.view)])
            self.assertNotIn(key, rendered)
            for secret in (first.token, first.account_secret, "same@example.test", "sensitive-fixture"):
                self.assertNotIn(secret, rendered + json.dumps(sent))
