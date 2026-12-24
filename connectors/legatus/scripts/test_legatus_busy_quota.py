"""Task #467 tests: quota polls between queued turns, and automatic error notices that cannot loop."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch
import zlib

from legatuslib import config, quota
from legatuslib.connector import store
from legatuslib.events import ERROR_REPLIES, ERROR_REPLY, NO_TEXT, is_automatic_notice
from legatuslib.quota import QuotaCache
from legatuslib.session import Session
from test_legatus_claude import _isolated_managed_check, _make_wrapper, _private_dir, _write_claude_account
from test_legatus_claude_quota import _trace_rows, _usage_calls, _user_turns
from test_legatus_host import Isolated, fixture

QUOTA = {"error_result": {"api_error_status": 429}}
SIGNED_OUT = {"error_result": {"api_error_status": 401}}
NOTICE = ERROR_REPLIES["quota"]
ACCOUNT = "acc-467/org-467"


class PollScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.cache = QuotaCache(clock=lambda: self.now, wall=lambda: 1_800_000_000.0 + self.now)
        self.addCleanup(self.cache.close)
        self.polls = self.cache.claude_usage

    def entry(self, name):
        return quota.ClaudeWindowEntry({"name": name, "used_pct": 5}, self.now, self.polls.wall(), source="poll")

    def succeed(self, *names):
        owner = object()
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
        started = self.polls.reserve_poll("a", owner, interval=300)
        self.polls.record_poll_success("a", owner, {n: self.entry(n) for n in names or quota.CLAUDE_PRIMARY_WINDOWS},
                                       poll_started_mono=started, interval=300)

    def test_error_delays_start_short_and_stop_at_an_hour(self):
        for interval, last in ((300, 3600), (7200, 7200)):
            with self.subTest(interval=interval):
                self.polls.accounts.clear()
                state = self.polls._state("a")[1]
                for want in (60, 180, 300, 600, 1200, 2400, last, last):
                    owner = object()
                    self.assertTrue(self.polls.try_begin_poll("a", owner, interval))
                    self.polls.reserve_poll("a", owner, interval=interval)
                    # The reservation of the failed request itself must not outlast a short retry.
                    self.assertEqual(self.polls.record_poll_error("a", owner, interval=interval), want)
                    self.assertEqual(state.next_poll_at, self.now + want)
                    self.now += want

    def test_one_timeout_is_retried_long_before_the_sample_expires(self):
        self.succeed()
        self.now += 300
        owner = object()
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
        self.polls.reserve_poll("a", owner, interval=300)
        self.now += 10
        self.polls.record_poll_error("a", owner, interval=300)
        self.now += 60
        self.assertIsNotNone(self.polls.sample_for("a"))
        self.succeed()
        self.assertEqual(self.polls.sample_for("a").measured, self.now)

    def test_cancelled_poll_gives_its_interval_back_but_keeps_a_short_floor(self):
        self.succeed()
        state = self.polls._state("a")[1]
        self.now += 400
        owner = object()
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
        self.polls.release_poll("a", owner)                       # nothing was written
        self.assertEqual(state.next_poll_at, 1300.0)
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
        self.polls.reserve_poll("a", owner, interval=300)
        self.assertEqual(state.next_poll_at, 1700.0)
        self.now += 5
        self.polls.release_poll("a", object())                    # a stranger's lease changes nothing
        self.assertEqual(state.next_poll_at, 1700.0)
        self.polls.release_poll("a", owner)
        self.assertEqual(state.next_poll_at, 1430.0)
        self.polls.release_poll("a", owner)
        self.assertEqual((state.next_poll_at, state.consecutive_errors), (1430.0, 0))
        self.now = 1429.0
        self.assertFalse(self.polls.try_begin_poll("a", owner, 300))
        self.now = 1430.0
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))

    def test_cancelling_a_retry_never_shortens_an_earlier_error_delay(self):
        state = self.polls._state("a")[1]
        for _ in range(4):
            owner = object()
            self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
            self.polls.record_poll_error("a", owner, interval=300)
            self.now = state.next_poll_at
        owner = object()
        self.assertTrue(self.polls.try_begin_poll("a", owner, 300))
        self.polls.reserve_poll("a", owner, interval=300)
        self.polls.release_poll("a", owner)
        self.assertEqual((state.next_poll_at, state.consecutive_errors), (self.now + 30, 4))
        # An older lease that settles late cannot reuse this poll's reservation.
        self.now += 30
        newer = object()
        self.assertTrue(self.polls.try_begin_poll("a", newer, 300))
        self.polls.release_poll("a", owner)
        self.assertIs(state.in_flight_owner, newer)

    def test_only_an_overdue_sample_and_one_session_wait(self):
        lease = type("Lease", (), {"closed": False})
        mine, other = lease(), lease()
        self.assertFalse(self.polls.overdue_poll("", mine))
        self.assertTrue(self.polls.overdue_poll("a", None))        # never measured
        self.succeed()
        for age, want in ((0, False), (479, False), (480, True), (700, True)):
            self.now = 1000.0 + age
            self.assertIs(self.polls.overdue_poll("a", None), want, age)
        self.assertTrue(self.polls.try_begin_poll("a", mine, 300))
        self.assertTrue(self.polls.overdue_poll("a", mine))
        self.assertFalse(self.polls.overdue_poll("a", other))
        self.assertFalse(self.polls.overdue_poll("a", None))
        mine.closed = True
        self.assertTrue(self.polls.overdue_poll("a", None))        # its connection is gone
        self.polls.record_poll_error("a", mine, interval=300)
        self.assertFalse(self.polls.overdue_poll("a", None))       # waiting out the error delay

    def test_a_window_the_account_does_not_have_is_not_overdue(self):
        self.succeed("5-hour window")
        self.now += 479
        self.assertFalse(self.polls.overdue_poll("a", None))
        self.now += 1
        self.assertTrue(self.polls.overdue_poll("a", None))

    def test_fresh_events_from_turns_keep_the_wait_away(self):
        self.succeed()
        self.now += 500
        for name in quota.CLAUDE_PRIMARY_WINDOWS:
            self.polls.record_in_band("a", name, self.entry(name), interval=300)
        self.assertFalse(self.polls.overdue_poll("a", None))


class NoticeTextTests(unittest.TestCase):
    def test_only_the_exact_host_text_is_a_notice(self):
        for text in (*ERROR_REPLIES.values(), ERROR_REPLY, NO_TEXT, f"  {NOTICE}\n"):
            self.assertTrue(is_automatic_notice(text), text)
        for text in ("", None, f"{NOTICE} I will wait.", f"> {NOTICE}", "Stopped on request."):
            self.assertFalse(is_automatic_notice(text), text)


class BusyBoardTests(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.wrapper = _make_wrapper(self.root)
        self.now = 1000.0
        self.cache = QuotaCache(clock=lambda: self.now, wall=lambda: time.time() + self.now - 1000.0)
        self.addCleanup(self.cache.close)
        self.owner_client = self.owner()
        self.pids, self.clients, self.traces = {}, {}, {}

    def seats(self, **scripts):
        """Join one fake Claude seat per script. All seats share one Anthropic account."""
        self.definition["providers"], self.definition["sessions"] = {}, []
        for name, script in scripts.items():
            handle = f"{name}-{zlib.crc32(self._testMethodName.encode()):08x}"
            profile = _private_dir(self.root / f"prof-{name}")
            _write_claude_account(profile, acc_uuid="acc-467", org_uuid="org-467", email=f"{name}@example.test")
            self.traces[name] = self.root / f"trace-{name}.jsonl"
            self.definition["providers"][name] = {
                "kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(profile),
                "env": {"LEGATUS_TEST_CLAUDE": json.dumps({"trace_file": str(self.traces[name]), **script})}}
            self.definition["sessions"].append(
                {"handle": handle, "provider": name, "workspace": str(self.workspace)})
        self.save_config()
        rows = config.load()[1]
        for name, row in zip(scripts, self.definition["sessions"]):
            _, invite = self.owner_client.call("POST", "/api/v1/admin/invites", {"handle": row["handle"]})
            self.cli("join", row["handle"], "--invite", "-", stdin=invite["code"] + "\n")
            creds = store.read_json(store.creds_path(row["handle"]))
            self.pids[name] = creds["principal_id"]
            self.clients[name] = fixture.Client(self.base, origin=None)
            self.clients[name].token = creds["token"]
        return {name: rows[row["handle"]] for name, row in zip(scripts, self.definition["sessions"])}

    def send(self, sender, to, body):
        client = self.owner_client if sender == "owner" else self.clients[sender]
        st, data = client.call("POST", "/api/v1/messages", {"to": self.pids[to], "body": body})
        self.assertEqual(st, 200, data)
        return data["message"]

    def chat(self, msg):
        _, page = self.owner_client.call("GET", f"/api/v1/conversations/{msg['conversation_id']}/messages")
        return [m["body"] for m in page["messages"]]

    def reactions(self, msg):
        return [r["emoji"] for r in self.app.message_view(msg["id"])["reactions"]]

    def run_async(self, rows, scenario):
        async def main():
            workers = {}
            with _isolated_managed_check():
                try:
                    for name, row in rows.items():
                        workers[name] = Session(row, asyncio.Event(), quota_cache=self.cache)
                        await asyncio.wait_for(workers[name].connect(), 10)
                    await scenario(workers)
                finally:
                    for worker in workers.values():
                        await worker.disconnect()
        asyncio.run(main())

    async def first_poll(self, *workers):
        for worker in workers:
            if worker.adapter._usage_task is not None:
                await asyncio.wait_for(asyncio.shield(worker.adapter._usage_task), 5)

    def test_two_agents_without_quota_stop_after_one_notice(self):
        rows = self.seats(amber=QUOTA, basil=QUOTA)
        first = self.send("amber", "basil", "Please take this over.")

        async def scenario(workers):
            for _ in range(4):
                for name in ("basil", "amber"):
                    await workers[name].step(True)
        self.run_async(rows, scenario)
        self.assertEqual(self.chat(first), ["Please take this over.", NOTICE])
        _, page = self.owner_client.call("GET", f"/api/v1/conversations/{first['conversation_id']}/messages")
        self.assertEqual(self.reactions(page["messages"][-1]), ["⚠️"])
        self.assertEqual([len(_user_turns(self.traces[n])) for n in ("amber", "basil")], [1, 1])

    def test_a_healthy_peer_gets_one_notice_until_a_turn_succeeds(self):
        turns = [QUOTA, QUOTA, {"reply_text": "Back now."}, QUOTA]
        rows = self.seats(amber={"reply_text": "Noted, I will wait."}, basil={"turns": turns})
        first = self.send("amber", "basil", "Please take this over.")

        async def scenario(workers):
            for _ in range(3):
                for name in ("basil", "amber"):
                    await workers[name].step(True)
            self.assertEqual(self.chat(first), ["Please take this over.", NOTICE, "Noted, I will wait."])
            self.send("owner", "basil", "Are you there?")
            await workers["basil"].step(True)
            again = self.send("amber", "basil", "And now?")
            await workers["basil"].step(True)
            self.assertEqual(self.chat(first)[-2:], ["And now?", NOTICE])
            self.assertEqual(self.reactions(again), [])
        self.run_async(rows, scenario)

    def test_two_agents_whose_turns_have_no_text_stop_too(self):
        for asks, answers, script in (("amber", "basil", {"reply_text": ""}), ("casey", "drew", QUOTA)):
            with self.subTest(asks=asks):
                rows = self.seats(**{asks: script, answers: {"reply_text": ""}})
                first = self.send(asks, answers, "Please take this over.")

                async def scenario(workers):
                    for _ in range(3):
                        for name in (answers, asks):
                            await workers[name].step(True)
                self.run_async(rows, scenario)
                self.assertEqual(self.chat(first), ["Please take this over.", NO_TEXT])

    def test_the_owner_is_told_every_failure_and_its_reason(self):
        rows = self.seats(basil={"turns": [QUOTA, QUOTA, SIGNED_OUT]})
        sent = []

        async def scenario(workers):
            for body in ("One", "Two", "Three"):
                sent.append(self.send("owner", "basil", body))
                await workers["basil"].step(True)
        self.run_async(rows, scenario)
        self.assertEqual(self.chat(sent[0]), ["One", NOTICE, "Two", NOTICE, "Three", ERROR_REPLIES["auth_required"]])
        self.assertEqual([self.reactions(m) for m in sent], [[], [], []])

    def test_a_peer_is_told_once_per_reason_also_after_a_restart(self):
        rows = self.seats(amber={"reply_text": "Hello."}, casey={"reply_text": "Hello."}, basil=QUOTA)
        sent = [self.send("amber", "basil", "One")]

        async def before(workers):
            await workers["basil"].step(True)
            sent.append(self.send("amber", "basil", "Two"))
            await workers["basil"].step(True)
        self.run_async({"basil": rows["basil"]}, before)

        async def after(workers):
            sent.append(self.send("amber", "basil", "Three"))
            await workers["basil"].step(True)
            other = self.send("casey", "basil", "Another chat")
            await workers["basil"].step(True)
            self.assertEqual(self.chat(other), ["Another chat", NOTICE])
            # Settled but still waiting for its reaction: a restart must not turn it into a thumbs-up.
            late = self.send("amber", "basil", "Four")
            _, got = self.clients["basil"].call("POST", "/api/v1/deliveries/claim", {"wait": 0})
            self.clients["basil"].call("POST", f"/api/v1/deliveries/{got['lease_id']}/delivered", {})
            store.ledger_set(rows["basil"]["handle"], late["id"], state="no_reply_pending", outcome="error_muted")
            workers["basil"].recover()
            self.assertEqual(self.reactions(late), ["⚠️"])
        self.run_async({"basil": rows["basil"]}, after)
        chat = ["One", NOTICE, "Two", "Three", "Four"]
        self.assertEqual(self.chat(sent[0]), chat)
        self.assertEqual([self.reactions(m) for m in sent], [[], ["⚠️"], ["⚠️"]])

        rows["basil"]["env"] = {"LEGATUS_TEST_CLAUDE": json.dumps({"trace_file": str(self.traces["basil"]), **SIGNED_OUT})}

        async def signed_out(workers):
            sent.append(self.send("amber", "basil", "Five"))
            await workers["basil"].step(True)
        self.run_async({"basil": rows["basil"]}, signed_out)
        self.assertEqual(self.chat(sent[0]), [*chat, "Five", ERROR_REPLIES["auth_required"]])
        for m in sent:
            self.assertEqual(store.ledger_get(rows["basil"]["handle"], m["id"])["state"], "acked")

    def test_queued_turns_leave_room_for_one_overdue_poll(self):
        script = {"reply_text": "done", "get_usage_delay": 0.3}
        rows = self.seats(amber=script, basil=script)
        order = lambda name: [r["kind"] if r["kind"] == "get_usage" else "turn" for r in _trace_rows(self.traces[name])
                              if r["kind"] == "get_usage" or r in _user_turns(self.traces[name])]

        async def scenario(workers):
            amber, basil = workers["amber"], workers["basil"]
            state = self.cache.claude_usage._state(ACCOUNT)[1]
            await self.first_poll(amber, basil)
            self.assertEqual(state.last_poll_ok_at, 1000.0)
            self.assertEqual(sum(len(_usage_calls(t)) for t in self.traces.values()), 1)
            for n in range(3):
                for name in ("amber", "basil"):
                    self.send("owner", name, f"job {n}")

            # Due but not urgent: the queued message goes first and the poll costs no interval.
            self.now = 1310.0
            with self.assertLogs("legatuslib.claude", level="WARNING") as logs:
                await amber.adapter.usage_for_checkin()
                await amber.step(False)
            self.assertIn("Claude quota poll: cancelled", logs.output[0])
            self.assertEqual(state.last_poll_ok_at, 1000.0)
            self.assertLessEqual(state.next_poll_at, 1340.0)

            # About to expire: one session finishes its poll first, the other takes its message at once.
            self.now = 1480.0
            before = [len(_usage_calls(self.traces[n])) for n in ("amber", "basil")]
            await asyncio.gather(amber.step(False), basil.step(False))
            after = [len(_usage_calls(self.traces[n])) for n in ("amber", "basil")]
            self.assertEqual(sum(after) - sum(before), 1)
            self.assertEqual(state.last_poll_ok_at, 1480.0)
            polled = "amber" if after[0] > before[0] else "basil"
            self.assertEqual(order(polled)[-2:], ["get_usage", "turn"])
            self.assertEqual([r for t in self.traces.values() for r in _trace_rows(t)
                              if r["kind"] == "get_usage_concurrent"], [])
            # Both seats report the shared sample.
            for worker in (amber, basil):
                self.assertEqual((await worker.adapter.usage_for_checkin()).measured, 1480.0)
        self.run_async(rows, scenario)

    def test_a_slow_poll_never_holds_a_stop_a_break_in_or_the_queue(self):
        rows = self.seats(amber={"reply_text": "done", "get_usage_responses": [{}] + [{"hang": True}] * 9})

        async def scenario(workers):
            amber = workers["amber"]
            await self.first_poll(amber)

            async def gap():
                started = time.monotonic()
                await amber._finish_overdue_usage_poll()
                amber.adapter._cancel_usage_poll()
                self.now += 30
                return time.monotonic() - started

            self.now = 1700.0
            with patch("legatuslib.session.USAGE_GAP_SECONDS", 0.4), self.assertLogs("legatuslib.claude"):
                self.assertGreaterEqual(await gap(), 0.35)
            with patch("legatuslib.session.USAGE_GAP_SECONDS", 4.0), self.assertLogs("legatuslib.claude"):
                amber._steer_keep_busy = True
                self.assertLess(await gap(), 2.0)
                amber._steer_keep_busy = False
                for event in (amber.stop, amber.restart_requested):
                    asyncio.get_running_loop().call_later(0.1, event.set)
                    self.assertLess(await gap(), 2.0)
                    event.clear()
            with patch("legatuslib.claude.USAGE_POLL_TIMEOUT", 0.2), self.assertLogs("legatuslib.claude") as logs:
                self.assertLess(await gap(), 5.0)
            self.assertIn("timeout", logs.output[0])
            self.assertEqual(self.cache.claude_usage._state(ACCOUNT)[1].consecutive_errors, 1)
            self.assertEqual(await amber.adapter.overdue_usage_poll(), None)     # waiting out the error delay
        self.run_async(rows, scenario)


if __name__ == "__main__":
    unittest.main()
