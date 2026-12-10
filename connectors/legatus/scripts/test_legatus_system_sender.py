"""Task #260 Batch C: a host that announces system_sender treats Lyra's watchdog turns as teammate-level status prompts."""
import asyncio
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parents[2]
for p in (str(SCRIPTS), str(REPO_ROOT / "server" / "tests"), str(REPO_ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_server as fixture  # noqa: E402
from legatuslib import config, identity  # noqa: E402
from legatuslib.connector import store  # noqa: E402
from legatuslib.session import SYSTEM_NOTICE, Session, turn_policy, turn_scope  # noqa: E402
from lyra_server.registry import clean_capabilities  # noqa: E402
from test_legatus_task215 import _IsolatedEnv  # noqa: E402  (a mixin, so its tests are not collected again)

LEVELS = ("deny_all", "read_only", "workspace_write", "allow_all", "full_access")


def cfg(host, teammate="allow_all", senders=("owner",), kind="acp"):
    return {"permission_policy": host, "teammate_policy": teammate, "guest_policy": "deny_all",
            "full_access_senders": list(senders), "kind": kind}


class SystemTurnPolicyTests(unittest.TestCase):
    def test_system_is_never_denied_by_default_and_never_above_a_teammate(self):
        for host in LEVELS:
            for teammate in LEVELS:
                for senders in (("owner",), ("owner", "agent")):
                    for kind in ("acp", "codex", "claude"):
                        c = cfg(host, teammate, senders, kind)
                        system, agent = turn_policy(c, "system"), turn_policy(c, "agent")
                        with self.subTest(host=host, teammate=teammate, senders=senders, kind=kind):
                            # Never the Owner's authority, and never the full_access escalation an agent can earn.
                            self.assertNotEqual(system, "full_access")
                            self.assertLessEqual(LEVELS.index(system), LEVELS.index(agent))
                            self.assertLessEqual(LEVELS.index(system), LEVELS.index("allow_all"))
                            if host != "deny_all" and teammate != "deny_all":
                                self.assertNotEqual(system, "deny_all")

    def test_system_matches_a_teammate_where_the_agent_has_no_escalation(self):
        for host, teammate, expected in [("allow_all", "allow_all", "allow_all"), ("allow_all", "read_only", "read_only"),
                                         ("workspace_write", "allow_all", "workspace_write"),
                                         ("full_access", "allow_all", "workspace_write"),
                                         ("full_access", "full_access", "workspace_write")]:
            with self.subTest(host=host, teammate=teammate):
                self.assertEqual(turn_policy(cfg(host, teammate), "system"), expected)
                self.assertEqual(turn_policy(cfg(host, teammate), "agent"), expected)

    def test_full_access_senders_cannot_lift_a_system_turn(self):
        c = cfg("full_access", "full_access", ("owner", "agent"))
        self.assertEqual(turn_policy(c, "owner"), "full_access")
        self.assertEqual(turn_policy(c, "agent"), "full_access")      # the agent escalation the Owner opted into
        self.assertEqual(turn_policy(c, "system"), "workspace_write")  # a system turn never gets it
        self.assertEqual(turn_policy(cfg("full_access", "full_access", ("owner", "agent"), "codex"), "system"), "workspace_write")

    def test_unknown_kinds_still_deny(self):
        self.assertEqual(turn_policy(cfg("full_access"), "unknown"), "deny_all")
        self.assertEqual(turn_policy(cfg("full_access"), "Systemic"), "deny_all")


def msg(kind, mid=1, audience=None, **extra):
    m = {"id": mid, "conversation_id": 7, "conversation_kind": "task", "conversation_title": "Task",
         "sender": {"id": 9, "kind": kind, "handle": "lyra" if kind == "system" else kind, "display_name": "Lyra watchdog"},
         "body": "Quiet for 30 minutes", **extra}
    if audience:
        m["progress_audience"] = audience
    return m


class TurnScopeTests(unittest.TestCase):
    def test_system_turn_is_never_owner_scoped_or_unrestricted(self):
        c = {"teammate_unrestricted": True}
        for policy in LEVELS:
            for batch in ([msg("system")], [msg("system"), msg("owner", 2)], [msg("system"), msg("agent", 2)]):
                with self.subTest(policy=policy, kinds=[m["sender"]["kind"] for m in batch]):
                    self.assertFalse(turn_scope(batch, policy, c)[2])
        # Controls: the Owner, and a teammate with the Owner's opt-in, still get the unrestricted scope.
        self.assertTrue(turn_scope([msg("owner")], "allow_all", c)[2])
        self.assertTrue(turn_scope([msg("agent")], "allow_all", c)[2])
        self.assertFalse(turn_scope([msg("agent")], "allow_all", {})[2])
        self.assertFalse(turn_scope([msg("guest")], "allow_all", c)[2])

    def test_private_progress_follows_the_servers_audience_for_system_turns(self):
        self.assertTrue(turn_scope([msg("system", audience="private")], "allow_all", {})[1])
        self.assertFalse(turn_scope([msg("system")], "allow_all", {})[1])
        self.assertFalse(turn_scope([msg("system", audience="coarse")], "allow_all", {})[1])
        self.assertFalse(turn_scope([msg("guest", audience="private")], "allow_all", {})[1])
        self.assertTrue(turn_scope([msg("owner", audience="private")], "allow_all", {})[1])
        self.assertTrue(turn_scope([msg("system", audience="private"), msg("agent", 2, audience="private")], "allow_all", {})[1])


class SystemSenderSessionTests(_IsolatedEnv, fixture.ServerCase):
    _seq = 0

    def setUp(self):
        super().setUp()
        SystemSenderSessionTests._seq += 1
        self.h = f"t260-w{SystemSenderSessionTests._seq}"
        self.definition["sessions"][0]["handle"] = self.h
        self.save_config()
        owner = self.owner()
        status, invite = owner.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(status, 200, invite)
        self.cli("join", self.h, "--invite", "-", stdin=invite["code"] + "\n")
        self.assertTrue(store.creds_path(self.h).exists())

    def session(self):
        return Session(config.load()[1][self.h], asyncio.Event())

    def test_check_in_announces_system_sender_and_the_server_keeps_it(self):
        async def run():
            w = self.session()
            try:
                caps = w.presence(True, False)["capabilities"]
                self.assertIs(caps["system_sender"], True)
                self.assertIs(w.presence(False, False)["capabilities"]["system_sender"], True)
                # The server's allowlist (Batch A) accepts exactly this key.
                self.assertIs(clean_capabilities(caps).get("system_sender"), True)
            finally:
                if w._owns_heartbeat_executor:
                    w._heartbeat_executor.shutdown(wait=False)
        asyncio.run(run())

    def test_a_system_message_reads_as_a_server_notice_never_as_the_owner(self):
        async def run():
            w = self.session()
            w.principal = {"display_name": "Test", "handle": self.h, "id": 1, "role": "agent"}
            w.header_tag = "a" * 32
            try:
                single = w.envelope(msg("system", 41))
                self.assertIn("(@lyra, kind=system)", single)
                self.assertIn(SYSTEM_NOTICE, single)
                self.assertNotIn("kind=owner", single)
                self.assertNotIn("Guest scope", single)
                for other in ("owner", "agent"):
                    self.assertNotIn(SYSTEM_NOTICE, w.envelope(msg(other, 42)))
                # A batch: the summary line never says owner when a system message is in it, and each message keeps its own kind.
                only = w.envelope_batch([msg("system", 43), msg("system", 44)])
                self.assertIn("(kind=system)", only.split("\n", 1)[0])
                self.assertNotIn("kind=owner", only)
                self.assertEqual(only.count(SYSTEM_NOTICE), 2)
                mixed = w.envelope_batch([msg("owner", 45), msg("system", 46)])
                self.assertNotIn("(kind=owner)", mixed.split("\n", 1)[0])
                self.assertIn("kind=system)", mixed)
                self.assertEqual(mixed.count(SYSTEM_NOTICE), 1)
                owner_only = w.envelope_batch([msg("owner", 47), msg("owner", 48)])
                self.assertIn("kind=owner", owner_only.split("\n", 1)[0])
                self.assertNotIn(SYSTEM_NOTICE, owner_only)
                intro = w.introduce(w.envelope(msg("system", 49)))
                self.assertIn("owner, agent, guest or system", intro)
            finally:
                if w._owns_heartbeat_executor:
                    w._heartbeat_executor.shutdown(wait=False)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
