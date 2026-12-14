"""Task #264 Batch C: Legatus reports API usage and its release.

Covers the durable usage outbox (stamping, the 20k cap, batches that never split a turn, created/duplicate/conflict/
invalid handling, 503 and network back-off, a restart between the write and the post), the Claude usage rows (calls
keyed by message id with subagents, price tiers, the runtime cost only when modelUsage reconciles), the API key hash at
check-in (never the key, only to a server with API pools), the running release, and, against this repository's own
server, a seat's check-in fields and an end-to-end drain that an older server would never see."""
import asyncio
import hmac
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parents[2]
for p in (str(SCRIPTS), str(REPO_ROOT / "server" / "tests"), str(REPO_ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_server as fixture  # noqa: E402
from legatuslib import acp, agy_usage, claude, config, dsh_usage, pool, release  # noqa: E402
from legatuslib.connector import LyraError, store  # noqa: E402
from legatuslib.events import Summary  # noqa: E402
from legatuslib.session import Session  # noqa: E402
from legatuslib.usage_outbox import BATCH, MAX_ROWS, UsageOutbox, clean_row  # noqa: E402
from test_legatus_task215 import _IsolatedEnv  # noqa: E402  (a mixin, so its tests are not collected again)

ROW = {"model": "claude-opus-5-5", "input_tokens": 10, "cache_read_tokens": None, "cache_write_tokens": None,
       "output_tokens": 5, "thinking_tokens": None}


class FakeClient:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, path, body=None, timeout=None, retries=2):
        self.calls.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(body)
        return answer


def statuses(*names):
    return lambda body: {"ok": True, "results": [{"status": names[i % len(names)]} for i in range(len(body["rows"]))]}


class UsageOutboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.box = UsageOutbox(self.dir)

    def test_rows_are_stamped_cleaned_and_durable(self):
        self.assertEqual(self.box.add("t:1", [ROW, {**ROW, "model": "claude-haiku-5-5"}, {"model": "x"},
                                              {**ROW, "input_tokens": -1}, {"used": 5, "size": 9}],
                                      finished_at=1796000000.0, message_id=42), 2)
        rows = [json.loads(line) for line in (self.dir / "usage-outbox.jsonl").read_text().splitlines()]
        self.assertEqual([(r["turn_id"], r["line_no"], r["message_id"]) for r in rows], [("t:1", 0, 42), ("t:1", 1, 42)])
        self.assertNotIn("used", json.dumps(rows))                     # context occupancy never becomes a usage row
        self.assertEqual(UsageOutbox(self.dir).pending_count(), 2)       # a restart reads them back
        self.assertIsNone(clean_row({**ROW, "input_tokens": 0, "output_tokens": 0}))
        native = clean_row(dict(ROW, provider="anthropic", cost_usd=0.01))
        self.assertEqual((native["cost_usd"], native["cost_verified"]), (0.01, False))
        for provider in (None, "deepseek", "other"):
            row = clean_row(dict(ROW, provider=provider, cost_usd=0.01, cost_verified=True))
            self.assertTrue({"cost_usd", "cost_verified"}.isdisjoint(row))

    def test_the_cap_drops_new_turns_and_says_so(self):
        with mock.patch("legatuslib.usage_outbox.MAX_ROWS", 3):
            self.assertEqual(self.box.add("a", [ROW, ROW]), 2)
            self.assertEqual(self.box.add("b", [ROW, ROW]), 0)
        self.assertEqual((self.box.pending_count(), self.box.dropped), (2, 2))
        self.assertEqual(MAX_ROWS, 20000)

    def test_drain_removes_accepted_rows_and_moves_rejects(self):
        self.box.add("t1", [ROW, ROW])
        self.box.add("t2", [ROW])
        self.box.add("t3", [ROW])
        client = FakeClient([lambda body: {"ok": True, "results": [{"status": "created"}, {"status": "duplicate"},
                                                                   {"status": "conflict"}, {"status": "invalid", "error": "bad"}]}])
        self.assertEqual(self.box.drain(client), (2, 2))
        self.assertEqual(self.box.pending_count(), 0)
        rejects = [json.loads(line) for line in (self.dir / "usage-rejects.jsonl").read_text().splitlines()]
        self.assertEqual([(r["turn_id"], r["_status"]) for r in rejects], [("t2", "conflict"), ("t3", "invalid")])
        self.assertEqual(self.box.reject_count(), 2)
        self.assertEqual(client.calls[0][:2], ("POST", "/api/v1/usage/turns"))

    def test_failures_keep_every_row_and_back_off(self):
        self.box.add("t1", [ROW])
        for failure in (LyraError(503, "billing_ingest_off"), OSError("down"), {"ok": True}):
            box = UsageOutbox(self.dir)
            self.assertEqual(box.drain(FakeClient([failure]), now=lambda: 100.0), (0, 0))
            self.assertEqual(box.pending_count(), 1)
            self.assertFalse(box.due(100.0))
            self.assertTrue(box.due(100.0 + 30))
        box = UsageOutbox(self.dir)
        box.drain(FakeClient([OSError("x")]), now=lambda: 0.0)
        box.drain(FakeClient([OSError("x")]), now=lambda: 0.0)
        self.assertEqual(box.backoff, 120.0)                             # doubles up to the ceiling
        box.drain(FakeClient([statuses("created")]))
        self.assertEqual((box.pending_count(), box.backoff), (0, 30.0))

    def test_batches_hold_at_most_100_rows_and_never_split_a_turn(self):
        for i in range(60):
            self.box.add(f"t{i}", [ROW, ROW])                           # 120 rows, two per turn
        client = FakeClient([statuses("created")] * 3)
        self.assertEqual(self.box.drain(client), (120, 0))
        sizes = [len(c[2]["rows"]) for c in client.calls]
        self.assertEqual(sizes, [BATCH, 20])
        for _, _, body in client.calls:
            turns = [r["turn_id"] for r in body["rows"]]
            self.assertEqual(len(set(turns)) * 2, len(turns))

    def test_a_restart_between_write_and_post_resends_and_the_server_dedups(self):
        self.box.add("t1", [ROW])
        UsageOutbox(self.dir).drain(FakeClient([OSError("crashed mid-post")]))
        again = UsageOutbox(self.dir)                                    # the next process
        self.assertEqual(again.drain(FakeClient([statuses("duplicate")])), (1, 0))
        self.assertEqual(again.pending_count(), 0)


class ClaudeUsageRowsTests(unittest.TestCase):
    CALLS = {
        "msg_1": {"model": "claude-opus-5-5", "input_tokens": 10, "cache_read_input_tokens": 1000,
                  "cache_creation_input_tokens": 50, "output_tokens": 200},
        "msg_2": {"model": "claude-opus-5-5", "input_tokens": 5, "output_tokens": 30},
        "sub_1": {"model": "claude-haiku-5-5", "input_tokens": 120000, "output_tokens": 7},
        "sub_2": {"model": "claude-haiku-5-5", "input_tokens": 2000, "output_tokens": 9},
    }

    def usage(self, inp, out, cread, cwrite, cost):
        return {"inputTokens": inp, "outputTokens": out, "cacheReadInputTokens": cread, "cacheCreationInputTokens": cwrite,
                "costUSD": cost, "contextWindow": 1000000}

    def test_rows_per_model_and_price_tier_with_exclusive_buckets(self):
        rows = {(r["model"], r["long_context"]): r for r in claude.billing_rows(self.CALLS)}
        opus = rows[("claude-opus-5-5", False)]
        self.assertEqual((opus["input_tokens"], opus["cache_read_tokens"], opus["cache_write_tokens"], opus["output_tokens"],
                          opus["thinking_tokens"], opus["cost_usd"]), (15, 1000, 50, 230, None, None))
        self.assertEqual(rows[("claude-haiku-5-5", True)]["input_tokens"], 120000)      # one request over 100K
        self.assertEqual(rows[("claude-haiku-5-5", False)]["input_tokens"], 2000)
        self.assertEqual(claude.billing_rows({}), [])

    def test_runtime_cost_only_when_model_usage_reconciles(self):
        calls = {k: v for k, v in self.CALLS.items() if k.startswith("msg")}
        seen = {}
        rows = claude.billing_rows(calls, {"modelUsage": {"claude-opus-5-5": self.usage(15, 230, 1000, 50, 0.012)}}, seen)
        self.assertEqual(rows[0]["cost_usd"], 0.012)                     # this turn's figures
        rows = claude.billing_rows(calls, {"modelUsage": {"claude-opus-5-5": self.usage(30, 460, 2000, 100, 0.030)}}, seen)
        self.assertEqual(rows[0]["cost_usd"], 0.018)                     # the process total grew by exactly this turn
        rows = claude.billing_rows(calls, {"modelUsage": {"claude-opus-5-5": self.usage(99, 1, 2, 3, 9.0)}}, seen)
        self.assertIsNone(rows[0]["cost_usd"])                           # neither: no runtime cost, the catalog prices it
        tiers = claude.billing_rows(self.CALLS, {"modelUsage": {"claude-haiku-5-5": self.usage(122000, 16, 0, 0, 0.1)}}, {})
        self.assertTrue(all(r["cost_usd"] is None for r in tiers if r["model"] == "claude-haiku-5-5"))   # two tiers: unsplit

    def test_calls_are_keyed_by_message_id_and_subagents_count(self):
        events = []
        stub = type("Stub", (), {})()
        stub.on_event, stub.connection = events.append, object()
        note, emit = claude.ClaudeSession._note_call_usage, claude.ClaudeSession._emit_billing
        note(stub, {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 1}})
        note(stub, {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 80}})
        note(stub, {"id": "s1", "model": "claude-haiku-5-5", "usage": {"input_tokens": 3, "output_tokens": 4}})
        note(stub, {"model": "claude-opus-5-5", "usage": {"input_tokens": 999}})         # no id: ignored
        emit(stub, {"is_error": True})                                   # a failed turn still bills its calls
        self.assertEqual(events[0]["kind"], "billing")
        rows = {r["model"]: r for r in events[0]["rows"]}
        self.assertEqual((rows["claude-opus-5-5"]["input_tokens"], rows["claude-opus-5-5"]["output_tokens"]), (10, 80))
        self.assertEqual(rows["claude-haiku-5-5"]["output_tokens"], 4)
        emit(stub, None)
        self.assertEqual(len(events), 1)                                 # nothing new: nothing emitted


    def test_counter_gap_and_mixed_output_completeness(self):
        model = "deepseek-flash"
        calls = {"a": dict(model=model, input_tokens=7, output_tokens=2),
                 "b": dict(model=model, input_tokens=6)}
        partial, seen = set(), {}
        row, = claude.billing_rows(calls, seen=seen, partial=partial)
        self.assertEqual((row["input_tokens"], row["output_tokens"]), (13, 2))
        self.assertEqual(partial, {(model, False)})
        snapshot = {"modelUsage": {model: self.usage(13, 4, 0, 0, 9.0)}}
        self.assertEqual(claude.billing_rows({}, snapshot, seen), [])
        # A replay of an old counter must not inflate a new, equally sized prompt.
        row, = claude.billing_rows(calls, snapshot, seen)
        self.assertEqual(row["output_tokens"], 2)
        partial.clear()
        row, = claude.billing_rows(calls, snapshot, {}, partial=partial)
        self.assertEqual(row["output_tokens"], 4)
        self.assertFalse(partial)
        snapshot.update(model="default", usage={"input_tokens": 13, "output_tokens": 4})
        row, = claude.billing_rows({}, snapshot, {}, provider="deepseek")
        self.assertEqual((row["model"], row["output_tokens"], row["cost_usd"]), (model, 4, None))

    def test_late_model_bucket_utility_only_and_resume_baseline(self):
        model = "deepseek-flash"
        calls = {"msg": dict(model=model, input_tokens=7, output_tokens=0)}
        seen = {}
        def result(inp, out, util):
            return {"modelUsage": {model: self.usage(inp, out, 0, 0, 9.0),
                                   "utility": self.usage(util, 1, 0, 0, 1.0)}}
        first = claude.billing_rows(calls, result(7, 2, 4), seen, provider="deepseek")
        self.assertEqual([(r["model"], r["output_tokens"], r["cost_usd"]) for r in first],
                         [(model, 2, None), ("utility", 1, None)])
        second = claude.billing_rows(calls, result(14, 5, 4), seen, provider="deepseek")
        self.assertEqual([(r["model"], r["output_tokens"]) for r in second], [(model, 3)])
        self.assertEqual(claude.billing_rows({}, result(14, 5, 4), seen), [])
        self.assertEqual(claude.billing_rows({}, result(14, 5, 4), {}, resumed=True), [])
        self.assertEqual(claude.billing_rows(calls, {"usage": {"input_tokens": 90,
                                                               "output_tokens": 8}})[0]["output_tokens"], 0)
        self.assertNotIn("cost_usd", clean_row(dict(ROW, provider="deepseek", cost_usd=5)))


class ApiAccountTests(unittest.TestCase):
    SECRET = "ab" * 32

    def reporting(self, **cfg):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = {"handle": "seat", "kind": "claude", "lyra_provider": "anthropic", "auth_mode": "api_key", "server": "x"}
        return pool.PoolReporting({**base, **cfg}, Path(tmp.name), {"account_secret": self.SECRET}, None)

    def exchange(self, rep, payload):
        sent = []
        client = type("C", (), {"checkin": lambda self, p: (sent.append(p), {"ok": True})[1]})()
        rep.exchange(client, dict(payload))
        return sent[0]

    def test_only_a_hash_and_only_to_a_server_with_api_pools(self):
        rep = self.reporting()
        payload = {"status": {}, "account": {"key": "x"}, "usage": {"metrics": []}, "billing_mode": "api"}
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-secret"}):
            first = self.exchange(rep, payload)
            self.assertNotIn("api_account", first)                       # an older server: the seat stays unpooled
            self.assertFalse({"account", "usage"} & set(first))
            rep.api_pools = True
            sent = self.exchange(rep, payload)
        key = pool.api_account_key(self.SECRET, "anthropic", "sk-ant-secret")
        self.assertEqual(sent["api_account"], {"provider": "anthropic", "key": key})
        self.assertRegex(key, r"^[0-9a-f]{32}$")
        self.assertNotIn("sk-ant-secret", json.dumps(sent))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertNotIn("api_account", self.exchange(rep, payload))  # no key: no hash, still billing_mode api

    def test_a_billing_mode_api_seat_of_another_kind_uses_its_named_variable(self):
        rep = self.reporting(kind="acp", auth_mode="subscription", billing_mode="api", lyra_provider="google",
                             api_key_env="GEMINI_API_KEY")
        rep.api_pools = True
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "g-key"}):
            sent = self.exchange(rep, {"status": {}, "account": {"key": "x"}})
        self.assertEqual(sent["api_account"]["provider"], "google")
        self.assertNotIn("account", sent)


class ApiKeyEnvConfigTests(_IsolatedEnv, unittest.TestCase):
    def test_provider_default_session_override_and_explicit_null(self):
        profile = config.private_directory(self.root / "profile")
        row = self.definition["sessions"][0]
        for kind, settings in (
            ("acp", {"command": ["agy", "acp"]}),
            ("claude", {"command": ["claude"], "profile_dir": str(profile)}),
            ("codex", {"command": [sys.executable, "app-server"]}),
            ("openai_local", {"base_url": "http://127.0.0.1:8080/v1"}),
        ):
            with self.subTest(kind=kind):
                self.definition["providers"]["agy"] = dict(settings, kind=kind, api_key_env="PROVIDER_KEY")
                row.pop("api_key_env", None)
                self.assertEqual(config.validate(self.definition)["agy-test"]["api_key_env"], "PROVIDER_KEY")
                row["api_key_env"] = "SESSION_KEY"
                self.assertEqual(config.validate(self.definition)["agy-test"]["api_key_env"], "SESSION_KEY")
                row["api_key_env"] = None
                self.assertIsNone(config.validate(self.definition)["agy-test"]["api_key_env"])

    def test_acp_rejects_invalid_and_reserved_key_names(self):
        provider = self.definition["providers"]["agy"]
        provider["billing_mode"] = "api"
        for scope, target in (("provider", provider), ("session", self.definition["sessions"][0])):
            for value in (False, 1, [], "", " KEY", "KEY ", "A=B", "A B", "A\tB", "A\x00B", "A\x7fB",
                          "GROK_AGENT", "kimi_session_id", "LyRa_LeGaTuS_NEW"):
                with self.subTest(scope=scope, value=value), mock.patch.dict(target, api_key_env=value):
                    with self.assertRaisesRegex(ValueError, "api_key_env"):
                        config.validate(self.definition)


class RunningReleaseTests(unittest.TestCase):
    def test_a_managed_install_reports_its_tag_subtree_and_protocol(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.assertIsNone(release.running_release(root, None))           # a source checkout reports nothing
        base = root / "release" / "live-1"
        (base / "connectors/legatus/scripts/legatuslib").mkdir(parents=True)
        (root / "release/active.json").write_text("{}")
        (base / "connectors/legatus/RELEASE_PROTOCOL").write_text("1\n")
        (base / "pin.json").write_text(json.dumps({"legatus_tree": "5" * 40}))
        fake = base / "connectors/legatus/scripts/legatuslib/release.py"
        fake.write_text("")
        self.assertIsNone(release.running_release(root, ("live-1", "t" * 40, 1)))          # not this process
        with mock.patch.object(release, "__file__", str(fake)):
            self.assertEqual(release.running_release(root, ("live-1", "t" * 40, 1)),
                             {"tag": "live-1", "legatus_tree": "5" * 40, "protocol": 1})
            (base / "pin.json").write_text("{}")
            self.assertIsNone(release.running_release(root, ("live-1", "t" * 40, 1)))


AGY_ID = "00000000-0000-4000-8000-000000000274"
AGY_NAME = "Antigravity ACP Server"
HYDROGEN = "gemini-4-hydrogen-high"
NEON = "gemini-4-neon-medium"


def transcript(profile):
    return profile / "antigravity-cli" / "brain" / AGY_ID / ".system_generated" / "logs" / "transcript.jsonl"


def append_steps(path, *items):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as out:
        for item in items:
            out.write((json.dumps(item) + "\n").encode())


def user(index):
    return dict(step_index=index, type="USER_INPUT", source="USER_EXPLICIT", status="DONE", content="private prompt")


def call(index, model=HYDROGEN, inp=100, cached=2000, out=20, **extra):
    return dict(dict(step_index=index, type="PLANNER_RESPONSE", source="MODEL", status="DONE", model=model,
                     input_tokens=inp, cache_read_tokens=cached, output_tokens=out, thinking="private thoughts"), **extra)


async def open_acp(adapter, profile, dispatch, *, name=AGY_NAME, resume=None, sid=AGY_ID):
    """Replay the 1.5.27 handshake, including an executable wrapper with no identifying name."""
    async def request(method, params, timeout):
        if method == "initialize":
            return {"agentInfo": {"name": name, "version": "1.5.27"}, "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True}}
        if method in ("session/new", "session/load"):
            return {"sessionId": sid}
        if method != "session/prompt":
            raise AssertionError(method)
        adapter._notification("session/update", {"sessionId": sid, "update": {
            "sessionUpdate": "usage_update", "used": 99999, "size": 200000}})
        return await dispatch()

    conn = mock.Mock(closed=False, last_response_seq=1, request=request, close=mock.AsyncMock())
    with mock.patch.object(acp.Connection, "open", new=mock.AsyncMock(return_value=conn)):
        await adapter.open(["wrapper", "acp"], log_path=adapter.workspace / "stderr", profile_dir=profile,
                           profile_arg=None, resume_id=resume)
    return conn


class AgyUsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name).resolve()
        self.path = transcript(self.profile)
        self.events = []
        self.adapter = acp.AcpSession(self.profile, self.events.append, env={"GEMINI_DIR": str(self.profile)})
        self.addAsyncCleanup(self.adapter.close)

    def bills(self):
        return [ev["rows"] for ev in self.events if ev["kind"] == "billing"]

    async def test_multistep_resume_distinct_models_rewrites_and_next_prompt(self):
        append_steps(self.path, user(0), call(1, inp=999999))
        steps = [
            [user(2), call(3, inp=10056, cached=0, out=601), dict(step_index=4, type="GENERIC"),
             call(5, NEON, 10, 300, 6), call(6, inp=3443, cached=9878, out=1123),
             call(6, inp=3443, cached=9878, out=1123),  # same step appears twice
             call(7, type="CHECKPOINT", source="SYSTEM"), call(8, "gemini-flash-worker-agy", 3, 9, 1)],
            [user(9), call(10, NEON, 7, 101, 8, content="x" * 70000)],
            [],  # no transcript delta, even though ACP sends both occupancy and usage metadata
        ]

        async def dispatch():
            append_steps(self.path, *steps.pop(0))
            return {"stopReason": "end_turn", "_meta": {"usage": {"totalTokens": 8675309, "inputTokens": 123456}}}

        await open_acp(self.adapter, None, dispatch, resume=AGY_ID)
        self.assertTrue(self.adapter.supports_billing)
        self.assertFalse(self.bills())
        await self.adapter.prompt("first")
        # Rewriting an earlier tool changes byte offsets but preserves the step indices.
        data = self.path.read_bytes().replace(b"private prompt", b"redacted")
        self.path.write_bytes(data)
        await self.adapter.prompt("second")
        await self.adapter.prompt("third")
        self.assertEqual(self.bills(), [
            [clean_row(dict(ROW, model=HYDROGEN, input_tokens=13499, cache_read_tokens=9878, output_tokens=1724)),
             clean_row(dict(ROW, model=NEON, input_tokens=10, cache_read_tokens=300, output_tokens=6)),
             clean_row(dict(ROW, model="gemini-flash-worker-agy", input_tokens=3, cache_read_tokens=9, output_tokens=1))],
            [clean_row(dict(ROW, model=NEON, input_tokens=7, cache_read_tokens=101, output_tokens=8))]])
        self.assertNotIn("private", json.dumps(self.bills()))
        self.assertEqual([e["kind"] for e in self.events if e["kind"] in ("billing", "turn.finished")],
                         ["billing", "turn.finished", "billing", "turn.finished", "turn.finished"])
        self.assertEqual(self.adapter._usage, {"used": 99999, "size": 200000})

    async def test_cancel_during_tool_then_error_and_retry(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def dispatch():
            if not started.is_set():
                append_steps(self.path, user(0), call(1), dict(step_index=2, type="GENERIC", status="CANCELED"))
                started.set()
                await cancelled.wait()
                return {"stopReason": "cancelled"}
            if len(self.bills()) == 1:
                append_steps(self.path, user(3), call(4, NEON, 7, 0, 5, status="ERROR"))
                raise acp.RpcError(-32000)
            append_steps(self.path, user(5), call(6, inp=8))
            return {"stopReason": "end_turn"}

        conn = await open_acp(self.adapter, self.profile, dispatch)
        conn.notify = mock.AsyncMock(side_effect=lambda *args: cancelled.set())
        turn = asyncio.create_task(self.adapter.prompt("one"))
        await asyncio.wait_for(started.wait(), 5)
        await self.adapter.cancel()
        self.assertEqual((await turn)["stopReason"], "cancelled")
        with self.assertRaises(acp.RpcError):
            await self.adapter.prompt("two")
        await self.adapter.prompt("three")
        self.assertEqual([(r["model"], r["input_tokens"]) for rows in self.bills() for r in rows],
                         [(HYDROGEN, 100), (NEON, 7), (HYDROGEN, 8)])
        self.assertEqual([e["kind"] for e in self.events if e["kind"] in ("billing", "turn.finished", "error")],
                         ["billing", "turn.finished", "billing", "error", "billing", "turn.finished"])

    async def test_abandoned_request_still_accounts_completed_calls(self):
        async def dispatch():
            append_steps(self.path, user(0), call(1), call(2, status="RUNNING"))
            raise asyncio.CancelledError()
        await open_acp(self.adapter, self.profile, dispatch)
        with self.assertRaises(asyncio.CancelledError):
            await self.adapter.prompt("cancel")
        self.assertEqual(self.bills()[0][0]["input_tokens"], 100)
        self.assertFalse(self.adapter.supports_billing)

    async def test_occupancy_only_wrapper_and_unsafe_session_never_enable_billing(self):
        async def dispatch():
            append_steps(self.path, user(0), call(1))
            return {"stopReason": "end_turn", "_meta": {"usage": {"totalTokens": 99999}}}
        for name, sid in [("other ACP", AGY_ID), (AGY_NAME, "../" + AGY_ID)]:
            await open_acp(self.adapter, self.profile, dispatch, name=name, sid=sid)
            await self.adapter.prompt("occupancy only")
            self.assertFalse(self.adapter.supports_billing)
            self.assertEqual(self.bills(), [])
            await self.adapter.close()

    def test_zero_row_turn_preserves_but_does_not_establish_support(self):
        meter = agy_usage.AgyUsage(self.path)

        def turn(index, step):
            baseline = meter.start()
            append_steps(self.path, user(index), step)
            return meter.finish(baseline)

        self.assertEqual(turn(0, dict(step_index=1, type="GENERIC", status="CANCELED")), [])
        self.assertFalse(meter.supported)
        self.assertEqual(len(turn(2, call(3))), 1)
        self.assertTrue(meter.supported)
        self.assertEqual(turn(4, dict(step_index=5, type="GENERIC", status="CANCELED")), [])
        self.assertTrue(meter.supported)

    def test_redirected_transcript_clears_support_and_never_bills(self):
        append_steps(self.path, user(0), call(1))
        meter = agy_usage.AgyUsage(self.path, resumed=True)
        self.assertTrue(meter.supported)
        next_prompt = agy_usage.AgyUsage(self.path, resumed=True)
        baseline = meter.start()
        other = self.profile / "other.jsonl"
        append_steps(other, user(2), call(3))
        self.path.unlink()
        try:
            self.path.symlink_to(other)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise
        self.assertEqual(meter.finish(baseline), [])
        self.assertFalse(meter.supported)
        self.assertTrue(next_prompt.supported)
        self.assertIsNone(next_prompt.start())
        self.assertFalse(next_prompt.supported)
        self.assertFalse(agy_usage.AgyUsage(self.path, resumed=True).supported)

    def test_reappearing_history_and_late_calls_are_never_rebilled(self):
        meter = agy_usage.AgyUsage(self.path, resumed=True)
        baseline = meter.start()
        append_steps(self.path, user(0), call(1))
        self.assertEqual(meter.finish(baseline), [])
        baseline = meter.start()
        append_steps(self.path, call(2, inp=999), user(3), call(4, inp=11))
        self.assertEqual([r["input_tokens"] for r in meter.finish(baseline)], [11])
        self.assertEqual(meter.finish(baseline), [])
        saved = self.path.read_bytes()
        self.path.write_bytes(b"")
        baseline = meter.start()
        self.path.write_bytes(saved)
        self.assertEqual(meter.finish(baseline), [])

    def test_final_write_race_and_torn_cancelled_tail(self):
        meter = agy_usage.AgyUsage(self.path)
        baseline = meter.start()
        append_steps(self.path, user(0), call(1), dict(step_index=2, type="GENERIC"))
        with mock.patch.object(agy_usage.time, "sleep", side_effect=lambda _: append_steps(self.path, call(3))):
            self.assertEqual(meter.finish(baseline)[0]["input_tokens"], 200)
        baseline = meter.start()
        append_steps(self.path, user(4), call(5, status="CANCELED"))
        with self.path.open("ab") as f:
            f.write(b'{"step_index":6,"type":"PLANNER_')
        self.assertEqual(meter.finish(baseline)[0]["input_tokens"], 100)

    async def test_invalid_buckets_and_unreadable_baseline_are_not_billed(self):
        async def dispatch():
            append_steps(self.path, user(0), call(1, cached=-1), call(2, out=True), call(3, inp="1"),
                         call(4, model="invalid\nname"), call(5, out=0, inp=0, cached=0), call(6, inp=None))
            return {"stopReason": "end_turn"}
        conn = await open_acp(self.adapter, self.profile, dispatch)
        await self.adapter.prompt("invalid")
        self.assertFalse(self.adapter.supports_billing)
        self.path.write_bytes(b"partial")
        async def rewrite(*args, **kwargs):
            self.path.write_bytes(b"")
            append_steps(self.path, user(0), call(1))
            return {"stopReason": "end_turn"}
        conn.request = rewrite
        await self.adapter.prompt("unreadable baseline")
        self.assertEqual(self.bills(), [])
        self.assertFalse(self.adapter.supports_billing)


DSH_ROUTE = '["deepseek-official","deepseek-flash"]'


def dsh_turn(turn=1, first=0, retry=False, steps=1):
    usage = dict(inputTokens=5, outputTokens=3, reasoningTokens=1, cacheReadTokens=11, cacheWriteTokens=0, totalTokens=19)
    chunk = dict(type="chunk", chunk=dict(type="usage", usage=usage))
    items = []
    def emit(kind, **data):
        items.append(dict(type=kind, seq=first + len(items), data=dict(turn=turn, **data)))
    emit("turn/start")
    for step in range(turn, turn + steps):
        emit("step/start", step=step)
        if retry:
            emit("assistant/attempt", step=step, stream=[chunk, chunk])
            emit("llm/retry", step=step)
            emit("llm/retry-started", step=step)
        emit("assistant/message", step=step, message=dict(source=dict(provider="deepseek-official", model="deepseek-flash")),
             usage=usage, stream=[chunk])
        emit("step/end", step=step)
    emit("turn/end")
    return items


def zstd_frame(items):
    # RFC 8878 single-segment frame with one raw block. No build-time codec dependency.
    raw = b"".join(json.dumps(item).encode() + b"\n" for item in items)
    return b"\x28\xb5\x2f\xfd\xa0" + len(raw).to_bytes(4, "little") + (len(raw)*8+1).to_bytes(3, "little") + raw


def dsh_late_frames():
    # Synthetic #291 append. Non-accounting events fill the four gaps in the sequence.
    events = dsh_turn(42)
    events[2:2] = [dict(type="progress", data={}) for _ in range(4)]
    for seq, event in enumerate(events, 486):
        event["seq"] = seq
    data = events[6]["data"]
    del data["stream"]
    data["usage"] = dict(inputTokens=1117, cacheReadTokens=40192, cacheWriteTokens=0,
                         outputTokens=3419, totalTokens=44728)
    # A raw block and a run of spaces in the assistant JSON, then a final raw
    # block. Exactly 17,420 bytes on disk, 68,052 bytes after decompression.
    data["message"]["text"] = "PAD"
    prefix, suffix = zstd_frame(events[6:])[12:].split(b"PAD")
    overhead = 9 + 3 * 3 + 1  # frame header, three block headers, repeated byte
    prefix += b"x" * (17420 - overhead - len(prefix) - len(suffix))
    run = 68052 - len(prefix) - len(suffix)
    tail = (b"\x28\xb5\x2f\xfd\xa0" + (68052).to_bytes(4, "little")
            + (len(prefix) * 8).to_bytes(3, "little") + prefix
            + (run * 8 + 2).to_bytes(3, "little") + b" "
            + (len(suffix) * 8 + 1).to_bytes(3, "little") + suffix)
    return zstd_frame(events[:3]), zstd_frame(events[3:5]), zstd_frame(events[5:6]), tail


class DshFrames:
    def use_dsh_frames(self):
        if not any(Path(p).is_file() for p in ("/usr/bin/zstd", "/opt/homebrew/bin/zstd", "/usr/local/bin/zstd")):
            # Platforms without a zstd executable still exercise the watermark and real ACP subprocess.
            def decode(stream):
                raw = bytearray()
                while header := stream.read(9):
                    if len(header) != 9 or header[:5] != b"\x28\xb5\x2f\xfd\xa0":
                        raise ValueError("frame")
                    start = len(raw)
                    while True:
                        block = stream.read(3)
                        tag = int.from_bytes(block, "little")
                        if len(block) != 3 or tag & 4:
                            raise ValueError("block")
                        size = tag >> 3
                        data = stream.read(1) * size if tag & 2 else stream.read(size)
                        if len(data) != size:
                            raise ValueError("torn")
                        raw.extend(data)
                        if tag & 1:
                            break
                    if len(raw) - start != int.from_bytes(header[5:], "little"):
                        raise ValueError("length")
                return bytes(raw)
            patch = mock.patch.object(dsh_usage, "_decode", decode)
            patch.start()
            self.addCleanup(patch.stop)


class DshUsageTests(DshFrames, _IsolatedEnv, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.env = dict(os.environ, DSH_HOME=str(self.root))
        self.meter = dsh_usage.DshUsage(AGY_ID, self.workspace, self.env, resumed=True)
        self.path = self.meter.path
        self.path.parent.mkdir(parents=True)
        self.header = dict(type="session", version=4, id=AGY_ID, cwd=str(self.workspace), isSeeded=False)
        self.use_dsh_frames()

    def append(self, data):
        with self.path.open("ab") as out:
            out.write(data)

    def append_after_stat(self, meter, data):
        original = meter._stat
        def racing_stat():
            snapshot = original()
            meter._stat = original
            self.append(data)
            return snapshot
        meter._stat = racing_stat

    def test_four_frames_growing_between_stat_and_open(self):
        self.append(zstd_frame([self.header] + dsh_turn(41, 481)))
        before = self.meter.start()
        first, second, third, tail = dsh_late_frames()
        self.assertEqual(len(tail), 17420)
        self.append(first + second + third)
        self.append_after_stat(self.meter, tail)
        rows = self.meter.finish(before, DSH_ROUTE)
        self.assertEqual(rows, [clean_row(dict(model="deepseek-flash", input_tokens=1117, cache_read_tokens=40192,
                                               cache_write_tokens=0, output_tokens=3419))])
        self.assertTrue(self.meter.supported)
        self.assertEqual(self.meter.finish(before, DSH_ROUTE), [])
        next_turn = self.meter.start()
        self.append(zstd_frame(dsh_turn(43, 495, retry=True)))
        self.assertEqual([row["input_tokens"] for row in self.meter.finish(next_turn, DSH_ROUTE)], [5, 5])

    def test_delayed_torn_tail_recovers_once(self):
        self.append(zstd_frame([self.header]))
        first, second, third, tail = dsh_late_frames()
        before = self.meter.start()
        self.append(first + second + third + tail[:200])
        elapsed = 0
        def flush(delay):
            nonlocal elapsed
            if elapsed < .25 <= elapsed + delay:
                self.append(tail[200:])
            elapsed += delay
        with mock.patch.object(dsh_usage, "time", sleep=flush, monotonic=lambda: elapsed):
            rows = self.meter.finish(before, DSH_ROUTE)
        self.assertEqual([row["output_tokens"] for row in rows], [3419])
        self.assertEqual(self.meter.finish(before, DSH_ROUTE), [])

    def test_second_turn_arriving_during_decode_invalidates_the_whole_append(self):
        self.append(zstd_frame([self.header]))
        before = self.meter.start()
        self.append(zstd_frame(dsh_turn(43, 495)))
        decode = dsh_usage._decode
        pending = [zstd_frame(dsh_turn(44, 500))]
        def concurrent_turn(stream):
            data = decode(stream)
            if pending:
                self.append(pending.pop())
            return data
        with mock.patch.object(dsh_usage, "_decode", concurrent_turn), mock.patch.object(dsh_usage.time, "sleep"):
            self.assertEqual(self.meter.finish(before, DSH_ROUTE), [])
        self.assertFalse(self.meter.supported)

    def test_unchanged_watermark_after_timeout_cannot_borrow_a_whole_late_turn(self):
        self.append(zstd_frame([self.header]))
        before = self.meter.start()
        with mock.patch.object(dsh_usage.time, "sleep") as pause:
            self.assertEqual(self.meter.finish(before), [])
        self.assertLessEqual(sum(call.args[0] for call in pause.call_args_list), 1)
        ambiguous = self.meter.start()
        self.append(b"".join(dsh_late_frames()))
        self.assertEqual(self.meter.finish(ambiguous), [])
        self.assertFalse(self.meter.supported)
        clean = self.meter.start()
        self.append(zstd_frame(dsh_turn(43, 495)))
        self.assertEqual([row["input_tokens"] for row in self.meter.finish(clean)], [5])

    def test_short_pipe_reads_and_decoded_limit(self):
        raw = b"x" * 68051 + b"\n"
        class ShortPipe(io.BytesIO):
            def read(self, n):
                return super().read(min(n, 4093))
        with mock.patch.object(dsh_usage, "_MAX_DECODED", len(raw)):
            self.assertEqual(dsh_usage._read_output(ShortPipe(raw)), raw)
            with self.assertRaises(ValueError):
                dsh_usage._read_output(ShortPipe(raw + b"x"))

    def test_growth_above_compressed_limit_never_reaches_decoder(self):
        self.append(zstd_frame([self.header]))
        before = self.meter.start()
        first, second, third, tail = dsh_late_frames()
        self.append(first + second + third)
        self.append_after_stat(self.meter, tail)
        with mock.patch.object(dsh_usage, "_decode") as decode, \
                mock.patch.object(dsh_usage, "_MAX_COMPRESSED", len(tail)):
            self.assertEqual(self.meter.finish(before), [])
        decode.assert_not_called()

    async def test_resume_occupancy_measured_then_late_then_missing(self):
        self.append(zstd_frame([self.header] + dsh_turn(40, 473)))
        update = {"sessionUpdate": "usage_update", "used": 99999, "size": 100000}
        self.fake([{"update": update}, {"stop": "end_turn"}], agentInfo={"name": "deepseek-harness-acp"},
                  agentCapabilities={"sessionCapabilities": {"resume": {}}},
                  handshake={"session/resume": {"before": [{"update": update}]}},
                  session={"models": {"currentModelId": DSH_ROUTE}})
        events = []
        ad = acp.AcpSession(self.workspace, events.append, env=self.env)
        self.addAsyncCleanup(ad.close)
        await ad.open(self.definition["providers"]["agy"]["command"], log_path=self.root / "log", resume_id=AGY_ID)
        self.assertEqual(ad.session_id, AGY_ID)
        self.assertIn("session/resume", self.trace.read_text(encoding="utf-8"))
        self.assertFalse(ad.supports_billing)
        self.assertTrue(ad.billing_pending)
        original = ad.connection.request
        async def dispatch(method, *args, **kw):
            if method == "session/prompt":
                self.append(zstd_frame(dsh_turn(41, 478, steps=2)))
            return await original(method, *args, **kw)
        with mock.patch.object(ad.connection, "request", dispatch):
            await ad.prompt("new")
        self.assertTrue(ad.supports_billing)
        self.assertEqual([e["rows"] for e in events if e["kind"] == "billing"], [[clean_row(dict(
            model="deepseek-flash", input_tokens=5, output_tokens=2, thinking_tokens=1,
            cache_read_tokens=11, cache_write_tokens=0))] * 2])
        async def late(method, *args, **kw):
            if method == "session/prompt":
                first, second, third, tail = dsh_late_frames()
                self.append(first + second + third)
                self.append_after_stat(ad._meter, tail)
            return await original(method, *args, **kw)
        with mock.patch.object(ad.connection, "request", late):
            await ad.prompt("late")
        self.assertTrue(ad.supports_billing)
        self.assertEqual([e["rows"][0]["output_tokens"] for e in events if e["kind"] == "billing"], [2, 3419])
        await ad.prompt("occupancy only")
        self.assertFalse(ad.supports_billing)
        self.assertFalse(ad.billing_pending)
        self.assertEqual([e["kind"] for e in events if e["kind"].startswith("billing")],
                         ["billing", "billing", "billing.missing"])
        await ad.close()
        await ad.open(self.definition["providers"]["agy"]["command"], log_path=self.root / "log", resume_id=AGY_ID)
        self.assertFalse(ad.supports_billing)
        self.assertFalse(ad.billing_pending)

    async def test_interrupted_first_read_does_not_reopen_as_pending(self):
        events = []
        ad = acp.AcpSession(self.workspace, events.append, env=self.env)
        self.addAsyncCleanup(ad.close)

        async def dispatch():
            return {"stopReason": "end_turn"}

        await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT)
        with mock.patch.object(ad._meter, "finish", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await ad.prompt("interrupted read")
        self.assertIsNone(ad.connection)
        await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT, resume=AGY_ID)
        self.assertFalse(ad.billing_pending)
        self.assertFalse(ad.supports_billing)
        self.assertEqual([e["kind"] for e in events if e["kind"].startswith("billing")], ["billing.missing"])

    async def test_dsh_cancel_and_error_account_before_outcome(self):
        self.append(zstd_frame([self.header]))
        self.fake([], agentInfo={"name": "deepseek-harness-acp"},
                  agentCapabilities={"sessionCapabilities": {"resume": {}}},
                  session={"models": {"currentModelId": DSH_ROUTE}})
        events = []
        ad = acp.AcpSession(self.workspace, events.append, env=self.env)
        self.addAsyncCleanup(ad.close)
        await ad.open(self.definition["providers"]["agy"]["command"], log_path=self.root / "log", resume_id=AGY_ID)
        async def dispatch(method, *args, **kw):
            self.assertEqual(method, "session/prompt")
            turn = 1 + sum(e["kind"] == "billing" for e in events)
            records = dsh_turn(turn, (turn - 1) * 5)
            records[2]["type"] = "assistant/attempt"
            del records[2]["data"]["usage"], records[2]["data"]["message"]
            self.append(zstd_frame(records))
            if turn == 1:
                return {"stopReason": "cancelled"}
            raise OSError("synthetic failure")
        with mock.patch.object(ad.connection, "request", dispatch):
            await ad.prompt("cancel")
            with self.assertRaises(OSError):
                await ad.prompt("failure")
        self.assertEqual([e["kind"] for e in events if e["kind"] in ("billing", "turn.finished", "error")],
                         ["billing", "turn.finished", "billing", "error"])

    def test_first_missing_baseline_then_no_call_then_measurement(self):
        self.assertEqual(self.meter.state, "pending")
        before = self.meter.start()  # Resumed session with no baseline.
        self.append(zstd_frame([self.header] + dsh_turn()))
        self.assertEqual(self.meter.finish(before), [])
        self.assertEqual(self.meter.state, "failed")
        before = self.meter.start()
        self.append(zstd_frame(dsh_turn(2, 5, steps=0)))
        self.assertEqual(self.meter.finish(before), [])
        self.assertEqual(self.meter.state, "failed")
        before = self.meter.start()
        self.append(zstd_frame(dsh_turn(3, 7)))
        self.assertEqual(len(self.meter.finish(before)), 1)
        self.assertEqual(self.meter.state, "measured")
        self.assertEqual(self.meter.finish(before), [])
        self.assertTrue(self.meter.supported)

    def test_retry_stream_tail_resume_gap_and_duplicate_finish(self):
        self.assertIsNone(self.meter.start())
        self.append(zstd_frame([self.header] + dsh_turn()))
        self.assertEqual(self.meter.finish(None), [])
        baseline = self.meter.start()
        self.append(zstd_frame(dsh_turn(2, 5, retry=True)))
        rows = self.meter.finish(baseline, DSH_ROUTE)
        self.assertEqual([(r["model"], r["input_tokens"]) for r in rows], [("deepseek-flash", 5)] * 2)
        self.assertEqual(self.meter.finish(baseline, DSH_ROUTE), [])
        baseline = self.meter.start()
        self.append(zstd_frame(dsh_turn(3, 13))[:-3])
        self.assertEqual(self.meter.finish(baseline), [])
        self.assertFalse(self.meter.supported)

    def test_empty_turn_keeps_support_and_replacement_breaks_baseline(self):
        self.append(zstd_frame([self.header]))
        before = self.meter.start()
        self.append(zstd_frame(dsh_turn()))
        self.assertEqual(len(self.meter.finish(before)), 1)
        before = self.meter.start()
        empty = dsh_turn(2, 5)
        empty[-1]["seq"] = 6
        self.append(zstd_frame([empty[0], empty[-1]]))
        self.assertEqual(self.meter.finish(before), [])
        self.assertTrue(self.meter.supported)
        before = self.meter.start()
        self.path.rename(self.path.with_suffix(".old"))
        self.append(zstd_frame([self.header] + dsh_turn(3, 7)))
        self.assertEqual(self.meter.finish(before), [])
        self.assertFalse(self.meter.supported)

    def test_redirected_session_is_not_a_resume_baseline(self):
        target = self.root / "other.zstd"
        target.write_bytes(zstd_frame([self.header]))
        try:
            self.path.symlink_to(target)
        except (NotImplementedError, OSError):
            self.skipTest("symlinks unavailable")
        self.assertIsNone(self.meter.start())

    def test_first_file_and_inconsistent_or_missing_samples(self):
        meter = dsh_usage.DshUsage(AGY_ID, self.workspace, self.env, resumed=False)
        before = meter.start()
        self.append(zstd_frame([self.header] + dsh_turn()))
        self.assertEqual(len(meter.finish(before)), 1)
        for invalid in ({"totalTokens": 80}, {"inputTokens": True}, {"reasoningTokens": 4}):
            turn = dsh_turn()
            turn[2]["data"]["usage"].update(invalid)
            self.assertIsNone(dsh_usage._turn(turn, DSH_ROUTE))
        turn = dsh_turn()
        del turn[2]["data"]["usage"]
        turn[2]["data"]["stream"] = []
        self.assertIsNone(dsh_usage._turn(turn, DSH_ROUTE))
        self.assertIsNone(dsh_usage._turn(dsh_turn()[:-1], DSH_ROUTE))
        self.assertIsNone(dsh_usage._turn(dsh_turn() + dsh_turn(2, 5), DSH_ROUTE))


class SeatUsageTests(DshFrames, _IsolatedEnv, fixture.ServerCase):
    _seq = 0

    def setUp(self):
        super().setUp()
        SeatUsageTests._seq += 1
        self.h = f"t264-u{SeatUsageTests._seq}"
        self.definition["sessions"][0]["handle"] = self.h
        self.definition["sessions"][0]["billing_mode"] = "api"
        self.save_config()
        owner = self.owner()
        status, invite = owner.call("POST", "/api/v1/admin/invites", {"handle": self.h})
        self.assertEqual(status, 200, invite)
        self.cli("join", self.h, "--invite", "-", stdin=invite["code"] + "\n")

    def session(self, **kw):
        return Session(config.load()[1][self.h], asyncio.Event(), **kw)

    def close(self, w):
        if w._owns_heartbeat_executor:
            w._heartbeat_executor.shutdown(wait=False)

    def test_check_in_carries_release_billing_mode_and_the_usage_capability(self):
        release_info = {"tag": "live-x", "legatus_tree": "5" * 40, "protocol": 1}
        async def run():
            w = self.session(connector_release=release_info)
            try:
                payload = w.presence(True, False)
                self.assertNotIn("usage_ledger", payload["capabilities"])     # no evidence of per-turn usage
                with mock.patch.dict(w.cfg, {"kind": "claude"}):
                    self.assertIs(w.presence(True, False)["capabilities"]["usage_ledger"], True)
                self.assertEqual((payload["connector_release"], payload["billing_mode"]), (release_info, "api"))
                self.assertFalse(w._guest_read_redaction)
                answer = await w.checkin(payload)
                self.assertEqual(answer["features"], {"usage_ledger": 1, "api_pools": 1, "guest_read_redaction": 1,
                                                     "memory_delta": 1, "skills": 1, "legatus_release": 1})
                self.assertIs(w._memory_delta_on, True)
                self.assertIs(w._skills_on, True)
                self.assertTrue(w._usage_ledger_on)
                self.assertTrue(w.pool.api_pools)
                self.assertTrue(w._guest_read_redaction)
                w.summary = Summary(audience="private", operational=True)
                w._recovery_summary = Summary(audience="private", operational=True)
                with mock.patch.object(w.client, "checkin") as post:
                    for flag in (0, 1, None, "1", True, 1, 0):
                        post.return_value = {} if flag is None else {
                            "features": {"guest_read_redaction": flag, "memory_delta": flag, "skills": flag}}
                        await w.checkin(payload)
                        self.assertIs(w._guest_read_redaction, type(flag) is int and flag == 1)
                        self.assertIs(w._memory_delta_on, type(flag) is int and flag == 1)
                        self.assertIs(w._skills_on, type(flag) is int and flag == 1)
                        # Once downgraded, a turn and its repair stay restricted until the next turn.
                        self.assertFalse(w.summary.operational)
                        self.assertFalse(w._recovery_summary.operational)
                row = self.app.db.one("SELECT connector_release, billing_mode FROM presence WHERE principal_id="
                                      "(SELECT id FROM principals WHERE handle=?)", (self.h,))
                self.assertEqual((json.loads(row["connector_release"]), row["billing_mode"]), (release_info, "api"))
            finally:
                self.close(w)
        asyncio.run(run())

    def test_acp_key_from_host_config_joins_google_api_pool_after_feature_check(self):
        self.definition["providers"]["agy"].update(kind="acp", lyra_provider="google", api_key_env="GEMINI_API_KEY")
        self.save_config()

        async def run():
            w = self.session()
            try:
                with mock.patch.object(w.client, "checkin", wraps=w.client.checkin) as checkin:
                    reply = await w.checkin(w.presence(True, False))
                    self.assertEqual(reply["features"]["api_pools"], 1)
                    self.assertNotIn("api_account", checkin.call_args.args[0])
                    self.assertNotIn("fixture-key", json.dumps(checkin.call_args.args[0]))
                    await w.checkin(w.presence(True, False))
                    sent = checkin.call_args.args[0]
                expected = hmac.digest(bytes.fromhex(w.pool.secret), b"lyra-api-account-v1\ngoogle\nfixture-key",
                                       "sha256").hex()[:32]
                self.assertEqual(sent.get("api_account"), {"provider": "google", "key": expected})
                self.assertNotIn("fixture-key", json.dumps(sent))
                self.assertEqual(w.client.me()["principal"]["pool_kind"], "api")
            finally:
                self.close(w)

        with mock.patch.dict("os.environ", GEMINI_API_KEY="fixture-key"):
            asyncio.run(run())

    def test_deepseek_pending_loss_reconnect_and_recovery_on_owner_board(self):
        self.use_dsh_frames()
        self.definition["providers"]["agy"].update(lyra_provider="deepseek", api_key_env="TEST_POOL_KEY")
        self.save_config()
        owner = self.owner()

        async def run():
            w = self.session()
            w.principal = w.client.me()["principal"]
            ad = w.adapter
            ad.env["DSH_HOME"] = str(self.root)
            header = dict(type="session", version=4, id=AGY_ID, cwd=str(self.workspace), isSeeded=False)
            turn = seq = 0

            async def dispatch():
                nonlocal turn, seq
                turn += 1
                records = dsh_turn(turn, seq, steps=0 if outcome == "empty" else 1)
                seq += len(records)
                path = ad._meter.path
                path.parent.mkdir(parents=True, exist_ok=True)
                frame = zstd_frame(([header] if turn == 1 else []) + records)
                with path.open("ab") as stream:
                    stream.write(frame[:-3] if outcome == "torn" else frame)
                return {"stopReason": "end_turn"}

            def payload(flag, attached=True):
                data = w.presence(attached, False)
                flags = {k: v for k, v in data["capabilities"].items() if k in ("usage_pending", "usage_ledger")}
                self.assertEqual(flags, {flag: True} if flag else {})
                return data

            async def check(flag, tokens, *, missing=False, attached=True):
                await w.checkin(payload(flag, attached))
                if w._usage_drain_task:
                    await w._usage_drain_task
                board = self.api(owner, "GET", "board")
                spend = next(p["spend"] for p in board["pools"] if p["id"] == pid)
                self.assertRegex(spend["text"], rf"\b{tokens} tok\b")
                self.assertEqual(spend["warning"], "1 seat without telemetry" if missing else None)

            try:
                payload(None)
                conn = await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT)
                await w.checkin(payload("usage_pending"))  # Negotiate API pool membership.
                await w.checkin(payload("usage_pending"))
                pid = w.client.me()["principal"]["pool_id"]
                self.assertIsNotNone(pid)
                peer = self.agent(owner, self.h + "-peer", provider="deepseek", checkin=False)
                key = pool.api_account_key(w.pool.secret, "deepseek", "fixture-309")
                self.checkin(peer, provider="deepseek", billing_mode="api", capabilities={"usage_ledger": True},
                             api_account={"provider": "deepseek", "key": key})
                row = dict(ROW, turn_id="peer", line_no=0, model="deepseek-flash", finished_at=self.clock())
                self.api(peer, "POST", "usage/turns", {"rows": [row]})
                await check("usage_pending", 15)
                await check(None, 15, missing=True, attached=False)
                conn.closed = True
                payload(None)  # A stale attached argument cannot revive a dead transport.
                await ad.close()
                await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT)
                w._cli_turn_id = "fixture-309"
                for outcome, flag, total, failures in (
                    ("empty", "usage_pending", 15, 0),
                    ("measured", "usage_ledger", 34, 0),
                    ("empty", "usage_ledger", 34, 0),
                    ("torn", None, 34, 1),
                    ("empty", None, 34, 1),
                    ("measured", "usage_ledger", 53, 1),
                ):
                    await ad.prompt(outcome)
                    await check(flag, total, missing=flag is None)
                    self.assertEqual(w.status["usage_missing"], failures)
                    if outcome == "torn":
                        await ad.close()
                        await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT, resume=AGY_ID)
                        await check(None, total, missing=True)
                await ad.close()
                payload(None)
                await open_acp(ad, self.root, dispatch, name=dsh_usage.AGENT, resume=AGY_ID)
                await check("usage_pending", 53)
                billed = self.app.db.all("SELECT turn_id FROM usage_ledger WHERE principal_id=? ORDER BY id",
                                         (w.principal["id"],))
                self.assertEqual([r["turn_id"] for r in billed], ["fixture-309:1", "fixture-309:2"])
            finally:
                await ad.close()
                self.close(w)

        with mock.patch.dict(os.environ, TEST_POOL_KEY="fixture-309"):
            asyncio.run(run())

    def test_deepseek_api_pool_combines_two_adapters_without_merging_seats(self):
        second = self.h + "-c"
        profile = config.private_directory(self.root / "private")
        self.definition["providers"]["agy"].update(lyra_provider="deepseek", api_key_env="TEST_POOL_KEY")
        self.definition["providers"]["ds"] = dict(kind="claude", command=["claude"], auth_mode="api_key",
                                                 lyra_provider="deepseek", profile_dir=str(profile))
        self.definition["sessions"].append(dict(handle=second, provider="ds", workspace=str(self.workspace)))
        self.save_config()
        status, invite = self.owner().call("POST", "/api/v1/admin/invites", {"handle": second})
        self.assertEqual(status, 200)
        self.cli("join", second, "--invite", "-", stdin=invite["code"] + "\n")

        async def run():
            cfg = config.load()[1]
            seats = [Session(cfg[h], asyncio.Event()) for h in (self.h, second)]
            try:
                for seat in seats:
                    for _ in range(2):
                        await seat.checkin(seat.presence(True, False))
                    seat._cli_turn_id = "same-claim"
                pool_id = seats[0].client.me()["principal"]["pool_id"]
                self.assertIsNotNone(pool_id)
                self.assertEqual(seats[1].client.me()["principal"]["pool_id"], pool_id)
                seats[0].on_event({"kind": "billing", "rows": dsh_usage._turn(dsh_turn(), DSH_ROUTE)})
                adapter = seats[1].adapter
                adapter._note_call_usage({"id": "m1", "model": "deepseek-flash",
                                          "usage": {"input_tokens": 7, "output_tokens": 0}})
                adapter._emit_billing({"modelUsage": {"deepseek-flash": {
                    "inputTokens": 7, "outputTokens": 2, "cacheReadInputTokens": 0,
                    "cacheCreationInputTokens": 0, "costUSD": 1.25}}})
                for seat in seats:
                    before = seat.usage_outbox.path.read_bytes()
                    self.assertEqual(seat.usage_outbox.drain(seat.client), (1, 0))
                    seat.usage_outbox.path.write_bytes(before)  # crash after acceptance, before removing the batch
                    again = UsageOutbox(seat.directory)
                    self.assertEqual(again.drain(seat.client), (1, 0))
                rows = self.app.db.all("SELECT principal_id, input_tokens, output_tokens, cache_read_tokens,"
                                       "thinking_tokens, cost_source FROM usage_ledger WHERE pool_id=?", (pool_id,))
                self.assertEqual(len(rows), 2)
                self.assertEqual(len({r["principal_id"] for r in rows}), 2)
                self.assertNotIn("native", [r["cost_source"] for r in rows])
                counts = [sum(r[k] or 0 for k in ("input_tokens", "output_tokens", "cache_read_tokens",
                                                  "thinking_tokens")) for r in rows]
                self.assertEqual(sorted(counts), [9, 19])
                board = self.owner().call("GET", "/api/v1/board")[1]
                card = next(p for p in board["pools"] if p["id"] == pool_id)
                self.assertIn("28 tok", card["spend"]["text"])
            finally:
                for seat in seats:
                    self.close(seat)

        with mock.patch.dict("os.environ", TEST_POOL_KEY="shared-test-key", ANTHROPIC_API_KEY="shared-test-key"):
            asyncio.run(run())

    def test_restart_keeps_deepseek_pool_and_deduplicates_compaction(self):
        self.definition["providers"]["agy"].update(lyra_provider="deepseek", api_key_env="TEST_POOL_KEY")
        self.save_config()

        async def run():
            first = self.session()
            try:
                for _ in range(2):
                    await first.checkin(first.presence(True, False))
                pool_id = first.client.me()["principal"]["pool_id"]
                self.assertIsNotNone(pool_id)
                first._cli_turn_id = "dispatch"
                first.on_event({"kind": "billing", "rows": dsh_usage._turn(dsh_turn(), DSH_ROUTE)})
                first.compaction.operation_id = "compact-request-1"
                first.active_mid = 123
                for _ in range(2):
                    first.on_event({"kind": "billing", "operation": "compact",
                                    "rows": [dict(ROW, model="deepseek-flash", cost_usd=4)]})
                first.on_event({"kind": "billing.missing", "operation": "compact"})
                self.assertEqual(first.usage_outbox.pending_count(), 2)
            finally:
                self.close(first)
            second = self.session()
            try:
                self.assertEqual(second.status["usage_missing"], 1)
                with mock.patch.object(second.client, "checkin", wraps=second.client.checkin) as post:
                    await second.checkin(second.presence(True, False))
                    self.assertEqual(post.call_args.args[0]["api_account"]["provider"], "deepseek")
                await second._usage_drain_task
                self.assertEqual(second.usage_outbox.pending_count(), 0)
                rows = self.app.db.all("SELECT pool_id, turn_id, message_id, cost_source FROM usage_ledger "
                                       "WHERE pool_id=? ORDER BY id", (pool_id,))
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["turn_id"], "dispatch:1")
                self.assertRegex(rows[1]["turn_id"], r"^compact:[a-f0-9]{64}$")
                self.assertIsNone(rows[1]["message_id"])
                self.assertNotIn("native", [r["cost_source"] for r in rows])
                with mock.patch.object(second.pool, "exchange", return_value={"ok": True}):
                    await second.checkin(second.presence(True, False))
                self.assertFalse(second.pool.api_pools)
            finally:
                self.close(second)
            third = self.session()
            try:
                self.assertFalse(third.pool.api_pools)
            finally:
                self.close(third)

        with mock.patch.dict("os.environ", TEST_POOL_KEY="synthetic-pool"):
            asyncio.run(run())

    def test_agy_capability_requires_measured_steps_and_ledger_uses_actual_models(self):
        async def run():
            w = self.session()
            path = transcript(self.root)

            async def dispatch():
                append_steps(path, user(0), call(1, inp=30), call(2, inp=8), call(3, NEON, 5, 6, 7))
                return {"stopReason": "end_turn"}

            try:
                w.principal = w.client.request("GET", "/api/v1/me")["principal"]
                await open_acp(w.adapter, self.root, dispatch)
                self.assertNotIn("usage_ledger", w.presence(True, False)["capabilities"])
                self.assertNotIn("usage_pending", w.presence(True, False)["capabilities"])
                w._cli_turn_id = "first"
                await w.adapter.prompt("test")
                self.assertTrue(w.presence(True, False)["capabilities"]["usage_ledger"])
                self.assertNotIn("usage_ledger", w.presence(False, False)["capabilities"])
                self.assertEqual(await asyncio.to_thread(w.usage_outbox.drain, w.client), (2, 0))
                rows = self.app.db.all(
                    "SELECT provider, model, input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, "
                    "thinking_tokens FROM usage_ledger WHERE turn_id='first:1' ORDER BY line_no")
                self.assertEqual([tuple(r) for r in rows], [
                    ("google", HYDROGEN, 38, 4000, None, 40, None), ("google", NEON, 5, 6, None, 7, None)])
                await w.adapter.close()
                await open_acp(w.adapter, self.root, dispatch, name="occupancy-only")
                self.assertNotIn("usage_ledger", w.presence(True, False)["capabilities"])
                self.assertNotIn("usage_pending", w.presence(True, False)["capabilities"])
            finally:
                await w.adapter.close()
                self.close(w)
        asyncio.run(run())

    def test_rows_reach_the_server_once_and_an_older_server_never_sees_them(self):
        async def run():
            w = self.session()
            try:
                w._cli_turn_id = "cli1"
                w.on_event({"kind": "billing", "rows": [ROW]})
                w.on_event({"kind": "billing", "rows": [dict(ROW, model="claude-haiku-5-5")]})
                self.assertEqual(w.usage_outbox.pending_count(), 2)
                # An older server's reply has no features: nothing is posted, the rows wait.
                with mock.patch.object(w.pool, "exchange", return_value={"ok": True}):
                    await w.checkin(w.presence(True, False))
                self.assertFalse(w._usage_ledger_on)
                self.assertEqual(w.usage_outbox.pending_count(), 2)
                # This server takes them; a resend after a crash is a duplicate.
                self.assertEqual(await asyncio.to_thread(w.usage_outbox.drain, w.client), (2, 0))
                pid = self.app.db.one("SELECT id FROM principals WHERE handle=?", (self.h,))[0]
                got = self.app.db.all("SELECT turn_id, line_no, provider, model FROM usage_ledger WHERE principal_id=? "
                                      "ORDER BY turn_id", (pid,))
                self.assertEqual([tuple(r) for r in got], [("cli1:1", 0, "google", "claude-opus-5-5"),
                                                           ("cli1:2", 0, "google", "claude-haiku-5-5")])
            finally:
                self.close(w)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
