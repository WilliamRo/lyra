"""§25 Task #207 tests: Claude idle zero-token get_usage polling (fake CLI & fake home only)."""
import asyncio
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys
import threading
import time
import unittest
from unittest.mock import patch
import zlib

from legatuslib import claude, config, health, identity, pool, probe, quota
from legatuslib.connector import account, store
from legatuslib.jsonrpc import TransportError
from legatuslib.quota import QuotaCache, Sample
from legatuslib.session import Session
from legatuslib.versions import Incompatible
from test_legatus_claude import (
    _isolated_managed_check,
    _make_wrapper,
    _private_dir,
    _private_write,
    _write_claude_account,
)
from test_legatus_host import Isolated, fixture


def _iso_after(seconds, *, base=None):
    ref = time.time() if base is None else base
    return datetime.fromtimestamp(ref + seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _trace_rows(trace_path):
    if not Path(trace_path).exists():
        return []
    return [json.loads(line) for line in Path(trace_path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _usage_calls(trace_path):
    return [r for r in _trace_rows(trace_path) if r.get("kind") == "get_usage"]


def _concurrent_usage_calls(trace_path):
    return [r for r in _trace_rows(trace_path) if r.get("kind") == "get_usage_concurrent"]


def _user_turns(trace_path):
    return [
        r for r in _trace_rows(trace_path)
        if r.get("kind") == "in" and isinstance(r.get("data"), dict) and r["data"].get("type") == "user"
    ]


async def _wait_usage_done(session, timeout=5.0):
    task = session._usage_task
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout)


async def _wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(interval)


class _DummyConn:
    def __init__(self, identity, closed=False):
        self.connection_identity = identity
        self.closed = closed


class _FakeClient:
    def __init__(self, handle, *, pool_id=7, secret="a" * 64):
        self.handle = handle
        self.pool_id = pool_id
        self.secret = secret
        self.sent = []

    def me(self, **_kwargs):
        return {"principal": {"handle": self.handle, "pool_id": self.pool_id, "pool_kind": "cloud", "is_pool_reporter": True}}

    def checkin(self, payload, **_kwargs):
        self.sent.append(payload)
        accepted = bool(payload.get("usage"))
        return {
            "account_secret": self.secret,
            "accepted_usage": accepted,
            "usage_pool_id": self.pool_id if accepted else None,
        }


class ParseClaudeUsageAndIsoTests(unittest.TestCase):
    def test_utilization_precise_fallback_and_zero_scale(self):
        wall = 1_800_000_000.0
        fut5 = _iso_after(3600, base=wall)
        fut7 = _iso_after(86400, base=wall)

        # 0.0 precise overrides non-zero utilization; 0.5 remains 0.5% (never 50%).
        parsed = claude.parse_claude_usage({
            "rate_limits_available": True,
            "rate_limits": {
                "five_hour": {"utilization": 55, "utilization_precise": 0.0, "resets_at": fut5},
                "seven_day": {"utilization": 9, "utilization_precise": 0.5, "resets_at": fut7},
            },
        }, wall_now=wall)
        self.assertIsNotNone(parsed)
        self.assertEqual([row for _, row, _ in parsed], [
            {"name": "5-hour window", "used_pct": 0.0, "remaining_pct": 100.0, "resets_at": str(int(wall + 3600))},
            {"name": "Weekly window", "used_pct": 0.5, "remaining_pct": 99.5, "resets_at": str(int(wall + 86400))},
        ])

        # Integer 0 precise + rounding to 1 decimal + fallback when absent or None.
        parsed2 = claude.parse_claude_usage({
            "rate_limits_available": True,
            "rate_limits": {
                "five_hour": {"utilization": 42, "utilization_precise": None},
                "seven_day": {"utilization": 33.44},
            },
        }, wall_now=wall)
        self.assertEqual([row for _, row, _ in parsed2], [
            {"name": "5-hour window", "used_pct": 42.0, "remaining_pct": 58.0},
            {"name": "Weekly window", "used_pct": 33.4, "remaining_pct": 66.6},
        ])

    def test_corrupt_fields_fail_closed_without_fallback(self):
        wall = 1_800_000_000.0
        valid_seven = {"utilization": 10.0, "resets_at": _iso_after(7200, base=wall)}
        for bad_precise in (True, False, "33.4", float("nan"), float("inf"), float("-inf"), -0.01, 100.01, [], {}):
            with self.subTest(bad_precise=repr(bad_precise)):
                self.assertIsNone(claude.parse_claude_usage({
                    "rate_limits_available": True,
                    "rate_limits": {
                        "five_hour": {"utilization": 25, "utilization_precise": bad_precise},
                        "seven_day": valid_seven,
                    },
                }, wall_now=wall))

        for bad_util in (True, False, None, "10", float("nan"), float("inf"), -1, 100.1, 10**400):
            with self.subTest(bad_util=repr(bad_util)):
                self.assertIsNone(claude.parse_claude_usage({
                    "rate_limits_available": True,
                    "rate_limits": {"five_hour": {"utilization": bad_util}, "seven_day": valid_seven},
                }, wall_now=wall))
                if bad_util is not None:
                    self.assertIsNone(claude.parse_claude_usage({
                        "rate_limits_available": True,
                        "rate_limits": {"five_hour": {"utilization_precise": bad_util, "utilization": 10}, "seven_day": valid_seven},
                    }, wall_now=wall))
                else:
                    self.assertIsNone(claude.parse_claude_usage({
                        "rate_limits_available": True,
                        "rate_limits": {"five_hour": {"utilization_precise": None}, "seven_day": valid_seven},
                    }, wall_now=wall))
        self.assertIsNone(claude.parse_claude_usage({
            "rate_limits_available": True,
            "rate_limits": {"five_hour": {}},
        }, wall_now=wall))

        for avail in (False, None, 1, 0, "true"):
            with self.subTest(avail=repr(avail)):
                self.assertIsNone(claude.parse_claude_usage({
                    "rate_limits_available": avail,
                    "rate_limits": {"seven_day": valid_seven},
                }, wall_now=wall))
        self.assertIsNone(claude.parse_claude_usage({"rate_limits": {"seven_day": valid_seven}}, wall_now=wall))

        for bad_payload in (None, [], "str", 123, {"rate_limits_available": True},
                            {"rate_limits_available": True, "rate_limits": []},
                            {"rate_limits_available": True, "rate_limits": {"five_hour": "bad"}},
                            {"rate_limits_available": True, "rate_limits": {"seven_day": []}}):
            with self.subTest(bad_payload=repr(bad_payload)):
                self.assertIsNone(claude.parse_claude_usage(bad_payload, wall_now=wall))

    def test_iso_resets_at_parsing_and_expiry_rules(self):
        wall = 1_800_000_000.0
        good_isos = [
            ("2026-12-08T06:04:15Z", 1796709855),
            ("2026-12-08T06:04:15z", 1796709855),
            ("2026-12-08T06:04:15+00:00", 1796709855),
            ("2026-12-08T14:04:15+08:00", 1796709855),
            ("2026-12-08T06:04:15.123456789Z", 1796709855),
            ("2026-12-08T06:04:15.5Z", 1796709855),
        ]
        for raw, expected in good_isos:
            with self.subTest(raw=raw):
                self.assertEqual(int(quota.parse_iso_epoch_seconds(raw)), expected)

        bad_isos = (
            None, True, 1800000000, "", "   ", "1800000000", "2026-12-08T06:04:15",
            "not-a-timestamp", "1970-01-01T00:00:00Z", "1969-12-31T23:59:59Z",
        )
        for bad in bad_isos:
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(quota.parse_iso_epoch_seconds(bad))
                if bad is not None:
                    self.assertIsNone(claude.parse_claude_usage({
                        "rate_limits_available": True,
                        "rate_limits": {
                            "five_hour": {"utilization": 10, "resets_at": bad},
                            "seven_day": {"utilization": 20, "resets_at": _iso_after(3600, base=wall)},
                        },
                    }, wall_now=wall))

        # Absent/None resets_at omits field; ended resets_at drops individual window; all ended returns None.
        parsed_partial = claude.parse_claude_usage({
            "rate_limits_available": True,
            "rate_limits": {
                "five_hour": {"utilization": 10, "resets_at": _iso_after(0, base=wall)},
                "seven_day": {"utilization": 0, "resets_at": None},
            },
        }, wall_now=wall)
        self.assertEqual([row for _, row, _ in parsed_partial], [{"name": "Weekly window", "used_pct": 0.0, "remaining_pct": 100.0}])

        self.assertIsNone(claude.parse_claude_usage({
            "rate_limits_available": True,
            "rate_limits": {
                "five_hour": {"utilization": 10, "resets_at": _iso_after(-1, base=wall)},
                "seven_day": None,
            },
        }, wall_now=wall))

    def test_privacy_allow_list_and_closed_metrics(self):
        wall = 1_800_000_000.0
        fut = _iso_after(3600, base=wall)
        sentinels = ("MODEL_SCOPED_SECRET_1", "SESSION_SECRET_2", "BEHAVIOR_SECRET_3", "EXTRA_SECRET_4", "SUB_SECRET_5")
        payload = {
            "rate_limits_available": True,
            "subscription_type": sentinels[4],
            "session": {"note": sentinels[1]},
            "behaviors": {"tips": [sentinels[2]]},
            "extra_usage": {"org": sentinels[3]},
            "rate_limits": {
                "seven_day": {"utilization": 14, "resets_at": fut},
                "five_hour": {"utilization": 6, "resets_at": fut},
                "seven_day_opus": {"utilization": 99},
                "seven_day_sonnet": {"utilization": 88},
                "model_scoped": [{"display_name": sentinels[0], "utilization": 77}],
            },
        }
        with patch("logging.Logger._log") as log_spy:
            parsed = claude.parse_claude_usage(payload, wall_now=wall)
        log_spy.assert_not_called()
        self.assertEqual([c for c, _, _ in parsed], ["5-hour window", "Weekly window"])
        dumped = json.dumps(parsed)
        for s in sentinels:
            self.assertNotIn(s, dumped)


class WindowMergeExpiryAndPoolTests(Isolated, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.profile = _private_dir(self.root / "claude-prof")
        _write_claude_account(self.profile, acc_uuid="acc-1", org_uuid="org-1")
        self.wrapper = _make_wrapper(self.root)
        self.now_mono = 1000.0
        self.now_wall = time.time()
        self.cache = QuotaCache(clock=lambda: self.now_mono, wall=lambda: self.now_wall)
        self.addCleanup(self.cache.close)

    def _adapter(self, *, script=None, cache=None):
        env = config.provider_environment({
            "kind": "claude",
            "profile_dir": self.profile,
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps(script or {"get_usage_unsupported": True})},
        })
        return claude.ClaudeSession(
            self.workspace,
            lambda _ev: None,
            env=env,
            quota_cache=cache or self.cache,
            quota_interval_seconds=300,
        )

    async def test_in_band_merge_weekly_non_collision_and_poll_preservation(self):
        ad = self._adapter(script={
            "trace_file": str(self.trace),
            "get_usage_delay": 0.15,
            "payload": {
                "rate_limits_available": True,
                "rate_limits": {
                    "five_hour": {"utilization_precise": 25.5, "resets_at": _iso_after(3600, base=self.now_wall)},
                    "seven_day": {"utilization_precise": 12.0, "resets_at": _iso_after(86400, base=self.now_wall)},
                },
            },
        })
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            conn = ad.connection

            # Separate five_hour + seven_day in-band frames merge without overwriting each other.
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "five_hour", "utilization": 0.10, "resetsAt": int(self.now_wall + 1800),
            }})
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day", "utilization": 0.42, "resetsAt": int(self.now_wall + 50000),
            }})
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "overage", "utilization": 0.05,
            }})
            merged = ad.rate_limits_usage()
            self.assertEqual([m["name"] for m in merged.metrics], ["5-hour window", "Weekly window", "Overage"])

            # Scoped seven_day_* in-band events are dropped cleanly without overwriting Weekly window or adding Claude window.
            for scoped in ("seven_day_sonnet", "seven_day_opus", "seven_day_oauth_apps", "seven_day_cowork", "seven_day_haiku"):
                ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": scoped, "utilization": 0.99, "resetsAt": int(self.now_wall + 5000),
                }})
            after_scoped = ad.rate_limits_usage()
            self.assertEqual([m["name"] for m in after_scoped.metrics], ["5-hour window", "Weekly window", "Overage"])
            self.assertEqual(after_scoped.metrics[1]["used_pct"], 42.0)

            # Advance past 300s in-band suppression (while staying < 600s MAX_AGE so Overage is still live pre-poll).
            self.now_mono += 300.0
            await ad.usage_for_checkin()
            await _wait_for(lambda: len(_usage_calls(self.trace)) >= 1)
            # In-band seven_day arriving AFTER poll_started_mono must survive authoritative poll snapshot; older overage drops.
            self.now_mono += 1.0
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day", "utilization": 0.88, "resetsAt": int(self.now_wall + 60000),
            }})
            await _wait_usage_done(ad)
            post_poll = ad.rate_limits_usage()
            self.assertEqual([(m["name"], m["used_pct"]) for m in post_poll.metrics], [
                ("5-hour window", 25.5),
                ("Weekly window", 88.0),
            ])

            # Confirm scoped event also cannot overwrite poll-sourced Weekly window.
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day_sonnet", "utilization": 0.99,
            }})
            still_ok = ad.rate_limits_usage()
            self.assertEqual(still_ok.metrics[1]["used_pct"], 88.0)
            self.assertEqual(len(still_ok.metrics), 2)
        finally:
            await ad.close()

    async def test_partial_poll_and_short_warnings_keep_weekly_until_due_refresh(self):
        def response(pct, weekly=None):
            limits = {"five_hour": {"utilization": pct}}
            if weekly is not None:
                limits["seven_day"] = {"utilization": weekly, "resets_at": _iso_after(86400, base=self.now_wall)}
            return {"payload": {"rate_limits_available": True, "rate_limits": limits}}

        ad = self._adapter(script={"trace_file": str(self.trace), "get_usage_responses": [
            response(80, 31), response(93), response(99, 37),
        ]})
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            await ad.usage_for_checkin()
            await _wait_usage_done(ad)
            first = ad.rate_limits_usage()
            for dt, used in ((300, 91), (299, 98)):
                self.now_mono += dt
                self.now_wall += dt
                ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": "five_hour", "utilization": used / 100,
                }})
                await ad.usage_for_checkin()
                await _wait_usage_done(ad)
                sample = ad.rate_limits_usage()
                self.assertEqual([m["used_pct"] for m in sample.metrics], [93 if dt == 300 else 98, 31])
                self.assertEqual(sample.metrics[1], first.metrics[1])
                self.assertEqual(len(_usage_calls(self.trace)), 2)
            # Partial polls and repeated warnings cannot renew the missing measurement.
            self.now_mono += 1
            self.now_wall += 1
            due = await ad.usage_for_checkin()
            self.assertEqual([m["name"] for m in due.metrics], ["5-hour window"])
            await _wait_usage_done(ad)
            self.assertEqual(len(_usage_calls(self.trace)), 3)
            self.assertEqual([m["used_pct"] for m in ad.rate_limits_usage().metrics], [99, 37])
        finally:
            await ad.close()

    async def test_weekly_reset_releases_only_in_band_suppression(self):
        ad = self._adapter(script={"trace_file": str(self.trace), "payload": {
            "rate_limits_available": True, "rate_limits": {"seven_day": {"utilization": 2}},
        }})
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            for key, seconds in (("seven_day", 20), ("five_hour", 1800)):
                ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": key, "utilization": 0.97, "resetsAt": int(self.now_wall + seconds),
                }})
            await ad.usage_for_checkin()
            self.assertIsNone(ad._usage_task)
            self.now_wall += 20
            self.now_mono += 20
            ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "five_hour", "utilization": 0.99,
            }})
            self.assertEqual(len((await ad.usage_for_checkin()).metrics), 1)
            await _wait_usage_done(ad)
            self.assertEqual(len(_usage_calls(self.trace)), 1)
            self.assertEqual([m["used_pct"] for m in ad.rate_limits_usage().metrics], [99, 2])
            await ad.usage_for_checkin()
            self.assertIsNone(ad._usage_task)
        finally:
            await ad.close()

    async def test_explicit_expired_poll_row_evicts_weekly_even_with_cached_future_reset(self):
        ad = self._adapter(script={"payload": {"rate_limits_available": True, "rate_limits": {
            "five_hour": {"utilization": 95},
            "seven_day": {"utilization": 38, "resets_at": _iso_after(-1, base=self.now_wall)},
        }}})
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day", "utilization": 0.38, "resetsAt": int(self.now_wall + 1000),
            }})
            sample = await ad.poll_usage_once()
            self.assertEqual([m["name"] for m in sample.metrics], ["5-hour window"])
            self.assertNotIn("Weekly window", ad._rate_limit_windows)
            self.assertEqual(ad.rate_limits_usage().metrics, sample.metrics)
        finally:
            await ad.close()

    def test_stale_weekly_stops_suppressing_without_shortening_backoff(self):
        coord = self.cache.claude_usage
        owner = object()

        def event(name):
            entry = quota.ClaudeWindowEntry({"name": name, "used_pct": 96}, self.now_mono, self.now_wall)
            coord.record_in_band("account", name, entry, interval=900)

        event("Weekly window")
        event("5-hour window")
        self.now_mono += quota.MAX_AGE - 1
        event("5-hour window")
        self.assertFalse(coord.try_begin_poll("account", owner, 900))
        self.now_mono += 1
        self.assertTrue(coord.try_begin_poll("account", owner, 900))
        self.assertFalse(coord.try_begin_poll("account", object(), 900))
        coord.reserve_poll("account", owner, interval=900)
        delay = coord.record_poll_error("account", owner, interval=900)
        self.now_mono += delay - 1
        event("5-hour window")
        self.assertFalse(coord.try_begin_poll("account", owner, 900))
        self.now_mono += 1
        self.assertTrue(coord.try_begin_poll("account", owner, 900))
        coord.release_poll("account", owner)

    async def test_per_window_expiry_and_pool_period_ended_drop(self):
        ad = self._adapter()
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            conn = ad.connection

            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "five_hour", "utilization": 0.15, "resetsAt": int(self.now_wall + 200),
            }})
            self.now_mono += 250.0
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day", "utilization": 0.30, "resetsAt": int(self.now_wall + 5000),
            }})

            # Expire 5h by resets_at while keeping Weekly window.
            self.now_wall += 200.0
            s1 = ad.rate_limits_usage()
            self.assertEqual([m["name"] for m in s1.metrics], ["Weekly window"])

            # Refresh 5h with far-future reset and expire it via MAX_AGE (600s) before Weekly window expires.
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "five_hour", "utilization": 0.05, "resetsAt": int(self.now_wall + 5000),
            }})
            # Weekly was measured at 1250.0, 5h at 1250.0 -> advance to 1750, add new Weekly, advance past 1850.
            self.now_mono += 400.0
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "seven_day", "utilization": 0.31, "resetsAt": int(self.now_wall + 5000),
            }})
            self.now_mono += 200.0  # 5h age = 600 >= MAX_AGE; Weekly age = 200 < MAX_AGE
            s2 = ad.rate_limits_usage()
            self.assertEqual([(m["name"], m["used_pct"]) for m in s2.metrics], [("Weekly window", 31.0)])

            self.now_mono += 400.0  # Weekly age = 600 >= MAX_AGE
            self.assertIsNone(ad.rate_limits_usage())

            # Defense in depth in pool.PoolReporting.exchange(): ended Sample via _sample_period_ended is omitted.
            hdir = _private_dir(self.state / "sessions" / "c-ended")
            creds = {"principal_id": 99, "server": "http://127.0.0.1", "token": "t", "account_secret": "a" * 64}
            identity.private_json(hdir / "credentials.json", creds)
            cfg = {
                "handle": "c-ended",
                "provider": "claude",
                "kind": "claude",
                "lyra_provider": "anthropic",
                "profile_dir": self.profile,
                "profile_arg": None,
                "profile_env": None,
                "account_report": False,
                "quota_cmd": None,
                "server": "http://127.0.0.1",
            }
            pr = pool.PoolReporting(cfg, hdir, creds, self.cache)
            pr.check_membership = False
            ended_sample = Sample(
                [{"name": "5-hour window", "used_pct": 10.0, "remaining_pct": 90.0, "resets_at": str(int(self.now_wall - 5))}],
                self.now_mono,
                self.now_wall,
                "acc-1/org-1",
            )
            fake_client = _FakeClient("c-ended")
            payload = {"status": {"busy": False, "attached": True}}
            pr.exchange(fake_client, payload, in_band=ended_sample, provider_connection=conn)
            self.assertNotIn("usage", fake_client.sent[0])
            self.assertEqual(pr.view["quota"], "waiting")
        finally:
            await ad.close()

    async def test_expired_in_band_does_not_override_fresh_poll_new_period(self):
        trace = self.root / "expired-inband-race.jsonl"
        ad = self._adapter(script={
            "trace_file": str(trace),
            "get_usage_delay": 0.5,
            "payload": {
                "rate_limits_available": True,
                "rate_limits": {
                    "five_hour": {"utilization_precise": 1.5, "resets_at": _iso_after(18000, base=self.now_wall)},
                    "seven_day": {"utilization_precise": 12.0, "resets_at": _iso_after(86400, base=self.now_wall)},
                },
            },
        })
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            conn = ad.connection
            await ad.usage_for_checkin()
            await _wait_for(lambda: len(_usage_calls(trace)) == 1)

            # Deliver an in-band five_hour event after poll start whose reset passes while get_usage waits.
            self.now_mono += 1.0
            ad._on_frame(conn, {"type": "rate_limit_event", "rate_limit_info": {
                "rateLimitType": "five_hour", "utilization": 0.95, "resetsAt": int(self.now_wall + 5),
            }})
            self.now_wall += 10.0

            await _wait_usage_done(ad)
            sample = ad.rate_limits_usage()
            self.assertIsNotNone(sample)
            self.assertEqual([(m["name"], m["used_pct"]) for m in sample.metrics], [
                ("5-hour window", 1.5),
                ("Weekly window", 12.0),
            ])

            # Direct coordinator check: aged-out (>= MAX_AGE) in-band entry also never overrides a fresh poll row.
            stale_entry = quota.ClaudeWindowEntry(
                {"name": "5-hour window", "used_pct": 99.0, "remaining_pct": 1.0},
                self.now_mono + 2.0,
                self.now_wall,
                int(self.now_wall + 5000),
                source="in_band",
            )
            self.cache.claude_usage.record_in_band(
                "acc-aged/org-1", "5-hour window", stale_entry, interval=300
            )
            self.now_mono += quota.MAX_AGE + 10.0
            fresh_poll = quota.ClaudeWindowEntry(
                {"name": "5-hour window", "used_pct": 3.0, "remaining_pct": 97.0},
                self.now_mono,
                self.now_wall,
                int(self.now_wall + 18000),
                source="poll",
            )
            self.cache.claude_usage.record_poll_success(
                "acc-aged/org-1",
                object(),
                {"5-hour window": fresh_poll},
                poll_started_mono=self.now_mono - quota.MAX_AGE - 20.0,
                interval=300,
            )
            aged_sample = self.cache.claude_usage.sample_for("acc-aged/org-1")
            self.assertEqual([(m["name"], m["used_pct"]) for m in aged_sample.metrics], [("5-hour window", 3.0)])
        finally:
            await ad.close()


class ConfigReloadAndCrossPlatformTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.profile = _private_dir(self.root / "claude-prof")
        _write_claude_account(self.profile)
        self.wrapper = _make_wrapper(self.root)

    def _base_doc(self, *, host_interval=None, claude_prov=None, agy_prov=None):
        doc = {
            "server": "http://127.0.0.1",
            "teammate_policy": "workspace_write",
            "workspaces": [str(self.workspace)],
            "providers": {
                "claude": claude_prov or {"kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile)},
                "agy": agy_prov or {"command": ["agy", "acp"], "profile_dir": str(_private_dir(self.root / "agy-prof"))},
            },
            "sessions": [
                {"handle": "c1", "provider": "claude", "workspace": str(self.workspace)},
                {"handle": "a1", "provider": "agy", "workspace": str(self.workspace)},
            ],
        }
        if host_interval is not None:
            doc["quota_interval_seconds"] = host_interval
        return doc

    def test_claude_quota_config_validation_and_floor(self):
        rows = config.validate(self._base_doc())
        self.assertEqual(rows["c1"]["quota_interval_seconds"], 300)
        self.assertEqual(rows["a1"]["quota_interval_seconds"], 180)
        self.assertIsNone(rows["c1"]["quota_cmd"])

        # Host-level 180 floors Claude to 300 while agy retains 180; host-level 600 inherited as 600.
        rows_180 = config.validate(self._base_doc(host_interval=180))
        self.assertEqual(rows_180["c1"]["quota_interval_seconds"], 300)
        self.assertEqual(rows_180["a1"]["quota_interval_seconds"], 180)
        rows_600 = config.validate(self._base_doc(host_interval=600))
        self.assertEqual(rows_600["c1"]["quota_interval_seconds"], 600)
        self.assertEqual(rows_600["a1"]["quota_interval_seconds"], 600)

        # Explicit interval < 300, non-int/bool, or quota_cmd refused for both isolated and host modes.
        fake_home = _private_dir(self.root / "fakehome")
        (fake_home / ".claude").mkdir()
        _write_claude_account(fake_home, acc_uuid="h-acc", org_uuid="h-org")
        host_prov = {"kind": "claude", "command": [str(self.wrapper)], "profile": "host"}
        with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
            self.assertEqual(config.validate(self._base_doc(claude_prov=host_prov))["c1"]["quota_interval_seconds"], 300)
            for bad in (299, 180, 60, 0, -1, True, False, "300"):
                with self.subTest(bad_interval=repr(bad)):
                    with self.assertRaises(ValueError):
                        config.validate(self._base_doc(claude_prov={**host_prov, "quota_interval_seconds": bad}))
                    with self.assertRaises(ValueError):
                        config.validate(self._base_doc(claude_prov={
                            "kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile),
                            "quota_interval_seconds": bad,
                        }))
            for base_prov in (host_prov, {"kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile)}):
                with self.assertRaises(ValueError):
                    config.validate(self._base_doc(claude_prov={**base_prov, "quota_cmd": ["python3", "-c", "pass"]}))

    def test_restart_provider_reloads_quota_interval(self):
        self.definition["providers"] = {
            "claude": {"kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile)}
        }
        self.definition["sessions"] = [{"handle": "c1", "provider": "claude", "workspace": str(self.workspace)}]
        self.save_config()
        creds = {"principal_id": 5, "server": "http://127.0.0.1", "token": "tok", "account_secret": "s" * 64}
        _private_dir(self.state / "sessions" / "c1")
        identity.private_json(store.creds_path("c1"), creds)
        cfg = config.validate(self.definition)["c1"]
        async def check_reload():
            session = Session(cfg, asyncio.Event())
            self.assertEqual(session.adapter.quota_interval_seconds, 300)
            self.definition["providers"]["claude"]["quota_interval_seconds"] = 420
            self.save_config()
            with _isolated_managed_check():
                await session.restart_provider()
            self.assertEqual(session.adapter.quota_interval_seconds, 420)
            self.assertEqual(session.pool.cfg["quota_interval_seconds"], 420)
            return session.status_path
        status_path = asyncio.run(check_reload())
        if os.name == "posix":
            for path in (self.cfg, store.creds_path("c1"), status_path):
                self.assertEqual(stat.S_IMODE(path.lstat().st_mode) & 0o077, 0, path)

    def test_windows_fixtures_userprofile_and_profile_env(self):
        # 1. Windows managed settings fixture + ProgramFiles + winreg.
        win_claude = self.root / "winhome" / ".claude"
        win_claude.mkdir(parents=True)
        prog_files = self.root / "ProgramFiles"
        (prog_files / "ClaudeCode").mkdir(parents=True)
        (prog_files / "ClaudeCode" / "managed-settings.json").write_text('{"x": "WIN_SECRET"}', encoding="utf-8")
        with patch.dict(os.environ, {"ProgramFiles": str(prog_files), "ProgramData": str(self.root / "ProgramData")}), \
                patch.object(claude, "_winreg_policy_present", return_value=False):
            with self.assertRaises(Incompatible) as ctx:
                claude.check_managed_settings(win_claude, _platform="win32")
            self.assertEqual(ctx.exception.kind, "claude_managed_settings")

        # 2. PureWindowsPath workspace slug calculation stays deterministic on Windows paths.
        slug, _, _ = claude._claude_project_slug(str(PureWindowsPath(r"C:\Users\example\work-repo")))
        self.assertIn("C--Users-example-work-repo", slug)

        # 3. Host mode reads fake Windows USERPROFILE home ignoring CLAUDE_CONFIG_DIR + case-insensitive Windows env.
        win_home = _private_dir(self.root / "win-userprofile")
        _write_claude_account(win_home, acc_uuid="win-acc", org_uuid="win-org", email="win@example.test")
        other_dir = _private_dir(self.root / "other-win-dir")
        _write_claude_account(other_dir, acc_uuid="wrong-acc", org_uuid="wrong-org", email="wrong@example.test")
        host_cfg = {
            "kind": "claude",
            "profile": "host",
            "lyra_provider": "anthropic",
            "profile_dir": None,
            "profile_arg": None,
            "profile_env": None,
            "account_report": False,
        }
        with patch.dict(os.environ, {"USERPROFILE": str(win_home), "HOME": str(win_home), "CLAUDE_CONFIG_DIR": str(other_dir)}), \
                patch.object(Path, "home", return_value=win_home):
            self.assertEqual(quota.local_identity(host_cfg), "win-acc/win-org")
        with patch.object(config.os, "name", "nt"):
            env_nt = config.provider_environment({"profile_env": "claude_config_dir", "profile_dir": other_dir, "env": {"custom_var": "v"}})
            self.assertEqual(env_nt["CLAUDE_CONFIG_DIR"], str(other_dir))
            self.assertEqual(env_nt["CUSTOM_VAR"], "v")


class SerializationDedupBackoffUnsupportedTests(Isolated, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.profile = _private_dir(self.root / "claude-prof")
        _write_claude_account(self.profile, acc_uuid="acc-1", org_uuid="org-1")
        self.wrapper = _make_wrapper(self.root)
        self.now_mono = 1000.0
        self.now_wall = time.time()
        self.cache = QuotaCache(clock=lambda: self.now_mono, wall=lambda: self.now_wall)
        self.addCleanup(self.cache.close)

    def _adapter(self, script, *, profile_dir=None, host_mode=False, cache=None, interval=300):
        cfg_env = {
            "kind": "claude",
            **({"profile": "host"} if host_mode else {"profile_dir": profile_dir or self.profile}),
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps(script)},
        }
        return claude.ClaudeSession(
            self.workspace,
            lambda _ev: None,
            env=config.provider_environment(cfg_env),
            host_mode=host_mode,
            quota_cache=cache or self.cache,
            quota_interval_seconds=interval,
        )

    async def test_turn_and_compact_cancel_inflight_poll(self):
        for op in ("prompt", "compact"):
            with self.subTest(op=op):
                self.cache.claude_usage.accounts.clear()
                self.cache.claude_usage.profiles.clear()
                trace = self.root / f"trace-{op}.jsonl"
                ad = self._adapter({"trace_file": str(trace), "get_usage_delay": 1.5, "reply_text": "fast ok"})
                try:
                    with _isolated_managed_check():
                        await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                    await ad.usage_for_checkin()
                    await _wait_for(lambda: len(_usage_calls(trace)) == 1)
                    started_epoch = ad._usage_epoch
                    state = self.cache.claude_usage._state("acc-1/org-1")[1]
                    self.assertIsNotNone(state.in_flight_owner)

                    t0 = time.monotonic()
                    if op == "prompt":
                        await ad.prompt("hello world")
                    else:
                        await ad.compact(5)
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 0.8)
                    self.assertGreater(ad._usage_epoch, started_epoch)
                    self.assertIsNone(state.in_flight_owner)
                    self.assertEqual(state.consecutive_errors, 0)
                    self.assertIsNone(state.last_poll_ok_at)
                    # The written request costs only the short floor, not the whole interval (Task #467).
                    self.assertEqual(state.next_poll_at, self.now_mono + 30.0)

                    await asyncio.sleep(1.6)
                    self.assertIsNone(ad.rate_limits_usage())
                    self.assertIsNone(state.last_poll_ok_at)
                    self.assertEqual(_concurrent_usage_calls(trace), [])
                finally:
                    await ad.close()

    async def test_cancelled_poll_keeps_only_a_short_floor_and_prewrite_abort_releases(self):
        prof_b = _private_dir(self.root / "prof-sib-b")
        _write_claude_account(prof_b, acc_uuid="acc-1", org_uuid="org-1", email="sibb@example.test")
        trace_a = self.root / "trace-cancel-a.jsonl"
        trace_b = self.root / "trace-cancel-b.jsonl"
        a = self._adapter({"trace_file": str(trace_a), "get_usage_delay": 1.5, "reply_text": "fast ok"})
        b = self._adapter({"trace_file": str(trace_b)}, profile_dir=prof_b)
        try:
            with _isolated_managed_check():
                await a.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                await b.open([str(self.wrapper)], log_path=None, profile_dir=prof_b)
            # Seat A writes get_usage at now_mono=1000.0 -> interval reserved until 1300.0, or 1030.0 once cancelled.
            await a.usage_for_checkin()
            await _wait_for(lambda: len(_usage_calls(trace_a)) == 1)
            state = self.cache.claude_usage._state("acc-1/org-1")[1]
            self.assertEqual(state.next_poll_at, 1300.0)
            await a.prompt("cancel inflight poll")
            self.assertIsNone(state.in_flight_owner)
            self.assertEqual(state.consecutive_errors, 0)
            self.assertEqual(state.next_poll_at, 1030.0)

            await b.usage_for_checkin()
            self.assertIsNone(b._usage_task)
            self.assertEqual(len(_usage_calls(trace_b)), 0)
            self.now_mono = 1029.0
            await b.usage_for_checkin()
            self.assertIsNone(b._usage_task)
            self.assertEqual(len(_usage_calls(trace_b)), 0)
            self.now_mono = 1030.0
            await b.usage_for_checkin()
            await _wait_usage_done(b)
            self.assertEqual(len(_usage_calls(trace_b)), 1)
        finally:
            await a.close()
            await b.close()

        # Pre-write abort: prompt cancels before get_usage bytes are written -> releases without consuming interval.
        self.cache.claude_usage.accounts.clear()
        self.cache.claude_usage.profiles.clear()
        self.now_mono = 2000.0
        trace_a2 = self.root / "trace-prewrite-a2.jsonl"
        trace_b2 = self.root / "trace-prewrite-b2.jsonl"
        a2 = self._adapter({"trace_file": str(trace_a2), "reply_text": "fast ok"})
        b2 = self._adapter({"trace_file": str(trace_b2)}, profile_dir=prof_b)
        orig_id = claude.anthropic_identity
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def gated_identity(profile_dir):
            nonlocal calls
            calls += 1
            if calls == 2:
                entered.set()
                release.wait(timeout=5.0)
            return orig_id(profile_dir)

        try:
            with _isolated_managed_check():
                await a2.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                await b2.open([str(self.wrapper)], log_path=None, profile_dir=prof_b)
            with patch.object(claude, "anthropic_identity", side_effect=gated_identity):
                await a2.usage_for_checkin()
                pending_task = a2._usage_task
                self.assertIsNotNone(pending_task)
                await _wait_for(entered.is_set)
                self.assertEqual(len(_usage_calls(trace_a2)), 0)
                await a2.prompt("preempt before write")
                release.set()
                await asyncio.gather(pending_task, return_exceptions=True)

            state2 = self.cache.claude_usage._state("acc-1/org-1")[1]
            self.assertEqual(len(_usage_calls(trace_a2)), 0)
            self.assertIsNone(state2.in_flight_owner)
            self.assertEqual(state2.next_poll_at, 0.0)

            await b2.usage_for_checkin()
            await _wait_usage_done(b2)
            self.assertEqual(len(_usage_calls(trace_b2)), 1)
            self.assertIsNotNone(b2.rate_limits_usage())
        finally:
            release.set()
            await a2.close()
            await b2.close()

    async def test_overflow_integer_payload_triggers_invalid_usage_backoff(self):
        trace = self.root / "overflow.jsonl"
        huge = 10**400
        script = {
            "trace_file": str(trace),
            "get_usage_responses": [
                {"payload": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": huge}}}},
                {"payload": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization_precise": huge, "utilization": 10}}}},
            ],
        }
        ad = self._adapter(script)
        try:
            with _isolated_managed_check(), self.assertLogs("legatuslib.claude", level="WARNING") as cm:
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                await ad.usage_for_checkin()
                await _wait_usage_done(ad)
                state = self.cache.claude_usage._state("acc-1/org-1")[1]
                self.assertEqual(state.consecutive_errors, 1)
                self.assertEqual(state.next_poll_at, 1060.0)
                self.assertIsNone(state.in_flight_owner)
                self.assertIsNone(ad.rate_limits_usage())

                # In-band rate_limit_event with huge int drops cleanly without breaking the connection.
                ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": "five_hour", "utilization": huge, "resetsAt": huge,
                }})
                self.assertFalse(ad.connection.closed)
                self.assertIsNone(ad.rate_limits_usage())

                # Second overflow payload advances backoff to error #2 -> +180s (1240.0).
                self.now_mono = 1060.0
                await ad.usage_for_checkin()
                await _wait_usage_done(ad)
                self.assertEqual(state.consecutive_errors, 2)
                self.assertEqual(state.next_poll_at, 1240.0)
                self.assertIsNone(state.in_flight_owner)
            self.assertIn("invalid_usage_payload", "\n".join(cm.output))
        finally:
            await ad.close()

    async def test_both_control_serialization_orderings_set_model_and_flag_settings(self):
        # Order A (Poll -> Switch): in-flight poll cancelled synchronously before write; epoch bumps; late reply dropped.
        for kind in ("set_model", "apply_flag_settings"):
            with self.subTest(order="poll_then_switch", kind=kind):
                self.cache.claude_usage.accounts.clear()
                self.cache.claude_usage.profiles.clear()
                trace = self.root / f"trace-a-{kind}.jsonl"
                ad = self._adapter({"trace_file": str(trace), "get_usage_delay": 1.2})
                try:
                    with _isolated_managed_check():
                        await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                    await ad.usage_for_checkin()
                    await _wait_for(lambda: len(_usage_calls(trace)) == 1)
                    ep = ad._usage_epoch
                    state = self.cache.claude_usage._state("acc-1/org-1")[1]
                    t0 = time.monotonic()
                    if kind == "set_model":
                        await ad.set_model(ad.choices.key("claude-sonnet-4-6", "high"))
                    else:
                        await ad.apply_flag_settings({"effortLevel": "high"})
                    self.assertLess(time.monotonic() - t0, 0.8)
                    self.assertGreater(ad._usage_epoch, ep)
                    self.assertIsNone(state.in_flight_owner)
                    self.assertEqual(state.consecutive_errors, 0)
                    self.assertEqual(state.next_poll_at, self.now_mono + 30.0)
                    self.assertFalse(ad._control_busy)
                    await asyncio.sleep(1.3)
                    self.assertIsNone(ad.rate_limits_usage())
                    self.assertIsNone(state.last_poll_ok_at)
                finally:
                    await ad.close()

        # Order B (Switch -> Poll): _control_busy blocks check-in, schedule, and pre-write recheck; idle resumes after switch.
        for kind in ("set_model", "apply_flag_settings"):
            with self.subTest(order="switch_then_poll", kind=kind):
                self.cache.claude_usage.accounts.clear()
                self.cache.claude_usage.profiles.clear()
                trace = self.root / f"trace-b-{kind}.jsonl"
                delay_key = "set_model_delay" if kind == "set_model" else "apply_flag_settings_delay"
                ad = self._adapter({"trace_file": str(trace), delay_key: 0.4})
                try:
                    with _isolated_managed_check():
                        await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                    sw = asyncio.create_task(
                        ad.set_model(ad.choices.key("claude-sonnet-4-6", "high"))
                        if kind == "set_model"
                        else ad.apply_flag_settings({"effortLevel": "high"})
                    )
                    await _wait_for(lambda: ad._control_busy)
                    self.assertIsNone(await ad.usage_for_checkin())
                    ad.schedule_usage_refresh(current_identity="acc-1/org-1")
                    self.assertIsNone(ad._usage_task)
                    self.assertEqual(len(_usage_calls(trace)), 0)

                    # Exercise pre-write recheck when switch begins while off-loop identity read runs.
                    orig_id = claude.anthropic_identity
                    flipped = {"done": False}
                    def prewrite_race(p):
                        if not flipped["done"]:
                            flipped["done"] = True
                        return orig_id(p)
                    with patch.object(claude, "anthropic_identity", side_effect=prewrite_race):
                        lease = claude._UsageLease(ad.connection)
                        await ad._refresh_usage(ad.connection, "acc-1/org-1", ad._usage_epoch, lease)
                    self.assertEqual(len(_usage_calls(trace)), 0)

                    await sw
                    self.assertFalse(ad._control_busy)
                    self.assertEqual(_concurrent_usage_calls(trace), [])

                    # Idle polling resumes cleanly once the switch finishes.
                    await ad.usage_for_checkin()
                    await _wait_usage_done(ad)
                    self.assertEqual(len(_usage_calls(trace)), 1)
                    self.assertIsNotNone(ad.rate_limits_usage())
                finally:
                    await ad.close()

    async def test_multi_session_dedup_in_band_suppression_and_distinct_accounts(self):
        fake_home = _private_dir(self.root / "fakehome")
        _write_claude_account(fake_home, acc_uuid="acc-1", org_uuid="org-1", email="host@example.test")
        prof_b = _private_dir(self.root / "prof-b")
        _write_claude_account(prof_b, acc_uuid="acc-1", org_uuid="org-1", email="seatb@example.test")
        prof_other = _private_dir(self.root / "prof-other")
        _write_claude_account(prof_other, acc_uuid="acc-other", org_uuid="org-2", email="other@example.test")

        tr1, tr2 = self.root / "t1.jsonl", self.root / "t2.jsonl"
        tr_h1, tr_h2, tr_o = self.root / "th1.jsonl", self.root / "th2.jsonl", self.root / "to.jsonl"
        s1 = self._adapter({"trace_file": str(tr1)})
        s2 = self._adapter({"trace_file": str(tr2)}, profile_dir=prof_b)
        h1 = self._adapter({"trace_file": str(tr_h1), "host_mode": True}, host_mode=True)
        h2 = self._adapter({"trace_file": str(tr_h2), "host_mode": True}, host_mode=True)
        other = self._adapter({"trace_file": str(tr_o), "payload": {
            "rate_limits_available": True,
            "rate_limits": {"five_hour": {"utilization_precise": 77.7}},
        }}, profile_dir=prof_other)
        with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}), _isolated_managed_check():
            try:
                await s1.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                await s2.open([str(self.wrapper)], log_path=None, profile_dir=prof_b)
                await h1.open([str(self.wrapper)], log_path=None, profile_dir=None)
                await h2.open([str(self.wrapper)], log_path=None, profile_dir=None)
                await other.open([str(self.wrapper)], log_path=None, profile_dir=prof_other)

                # isolated + isolated + host + host on same account -> 1 get_usage RPC total within 300s!
                await s1.usage_for_checkin()
                await _wait_usage_done(s1)
                self.assertEqual(len(_usage_calls(tr1)), 1)
                self.assertIsNotNone(await s2.usage_for_checkin())
                self.assertIsNotNone(await h1.usage_for_checkin())
                self.assertIsNotNone(await h2.usage_for_checkin())
                self.assertEqual(len(_usage_calls(tr2)) + len(_usage_calls(tr_h1)) + len(_usage_calls(tr_h2)), 0)

                # Advance +299s -> still suppressed; +1s -> 1 refresh.
                self.now_mono += 299.0
                await h1.usage_for_checkin()
                self.assertIsNone(h1._usage_task)
                self.now_mono += 1.0
                await h1.usage_for_checkin()
                await _wait_usage_done(h1)
                self.assertEqual(len(_usage_calls(tr_h1)), 1)

                # Distinct account polls independently with isolated cache.
                await other.usage_for_checkin()
                await _wait_usage_done(other)
                self.assertEqual(len(_usage_calls(tr_o)), 1)
                self.assertEqual(other.rate_limits_usage().metrics[0]["used_pct"], 77.7)
                self.assertNotEqual(s1.rate_limits_usage().metrics[0]["used_pct"], 77.7)

                # In-band suppression: single 5h window still allows idle poll when due; both windows suppress until +300s.
                self.now_mono += 300.0
                s1._on_frame(s1.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": "five_hour", "utilization": 0.2, "resetsAt": int(self.now_wall + 1000),
                }})
                s1._on_frame(s1.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": "seven_day", "utilization": 0.4, "resetsAt": int(self.now_wall + 50000),
                }})
                self.now_mono += 200.0
                await s2.usage_for_checkin()
                self.assertIsNone(s2._usage_task)
                self.now_mono += 100.0
                await s2.usage_for_checkin()
                await _wait_usage_done(s2)
                self.assertEqual(len(_usage_calls(tr2)), 1)

                # Single in-band window (without seven_day) does NOT suppress once due.
                self.now_mono += 300.0
                s1._rate_limit_windows.clear()
                self.cache.claude_usage._state("acc-1/org-1")[1].windows.clear()
                s1._on_frame(s1.connection, {"type": "rate_limit_event", "rate_limit_info": {
                    "rateLimitType": "five_hour", "utilization": 0.1, "resetsAt": int(self.now_wall + 1000),
                }})
                await s1.usage_for_checkin()
                await _wait_usage_done(s1)
                self.assertEqual(len(_usage_calls(tr1)), 2)
            finally:
                for ad in (s1, s2, h1, h2, other):
                    await ad.close()

    async def test_profile_switch_barrier_isolated_and_host_and_midflight_change(self):
        fake_home = _private_dir(self.root / "fakehome")
        _write_claude_account(fake_home, acc_uuid="acc-a", org_uuid="org-1", email="a@example.test")
        prof_seed_b = _private_dir(self.root / "prof-seed-b")
        _write_claude_account(prof_seed_b, acc_uuid="acc-b", org_uuid="org-1", email="b@example.test")
        prof_iso = _private_dir(self.root / "prof-iso")
        _write_claude_account(prof_iso, acc_uuid="acc-a", org_uuid="org-1", email="iso-a@example.test")

        # Seed B's coordinator entry from another session so we prove the A -> B barrier blocks stale B until fresh poll.
        seed_b = self._adapter({"payload": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization_precise": 61.0}}}}, profile_dir=prof_seed_b)
        ad_iso = self._adapter({"get_usage_delay": 0.15}, profile_dir=prof_iso)
        ad_host = self._adapter({"host_mode": True}, host_mode=True)
        with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}), _isolated_managed_check():
            try:
                await seed_b.open([str(self.wrapper)], log_path=None, profile_dir=prof_seed_b)
                await seed_b.usage_for_checkin()
                await _wait_usage_done(seed_b)
                self.assertEqual(seed_b.rate_limits_usage().metrics[0]["used_pct"], 61.0)

                # Isolated: open on A, inject mid-flight switch A -> B -> logs ONLY identity_changed and discards.
                await ad_iso.open([str(self.wrapper)], log_path=None, profile_dir=prof_iso)
                ad_iso._on_frame(ad_iso.connection, {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.2}})
                self.assertIsNotNone(ad_iso.rate_limits_usage())
                with self.assertLogs("legatuslib.claude", level="WARNING") as cm:
                    await ad_iso.usage_for_checkin()
                    await asyncio.sleep(0.05)
                    _write_claude_account(prof_iso, acc_uuid="acc-b", org_uuid="org-1", email="SECRET_ISO_B@example.test")
                    await _wait_usage_done(ad_iso)
                self.assertIn("identity_changed", "\n".join(cm.output))
                self.assertNotIn("SECRET_ISO_B", "\n".join(cm.output))
                self.assertIsNone(ad_iso.rate_limits_usage())
                self.assertIsNone(await ad_iso.usage_for_checkin())

                # Host mode A -> B across check-ins: blocks pre-existing B sample until fresh post-switch poll arrives.
                await ad_host.open([str(self.wrapper)], log_path=None, profile_dir=None)
                ad_host._on_frame(ad_host.connection, {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.15}})
                self.assertIsNotNone(ad_host.rate_limits_usage())
                _write_claude_account(fake_home, acc_uuid="acc-b", org_uuid="org-1", email="host-b@example.test")
                self.assertIsNone(await ad_host.usage_for_checkin())
                self.assertIsNone(ad_host.rate_limits_usage())

                # Reopen host adapter on B cleanly -> barrier still guards until a fresh post-switch measurement arrives.
                await ad_host.close()
                await ad_host.open([str(self.wrapper)], log_path=None, profile_dir=None)
                self.assertIsNone(ad_host.rate_limits_usage())
                self.now_mono += 300.0
                await ad_host.usage_for_checkin()
                self.assertIsNone(ad_host.rate_limits_usage())
                await _wait_usage_done(ad_host)
                self.assertEqual(ad_host.rate_limits_usage().metrics[0]["used_pct"], 33.4)
            finally:
                for ad in (seed_b, ad_iso, ad_host):
                    await ad.close()

    async def test_exponential_backoff_sequence_without_extending_grace_and_fixed_tokens(self):
        trace = self.root / "backoff.jsonl"
        err_sentinel = "BACKOFF_RAW_ERR_SENTINEL"
        script = {
            "trace_file": str(trace),
            "get_usage_responses": [
                {},  # #0 initial success at t=1000
                {"error": err_sentinel},  # #1 at t=1300 -> backoff 60 (due 1360)
                {"unavailable": True},    # #2 at t=1360 -> backoff 180 (due 1540)
                {"payload": {"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": True}}}},  # #3 at 1540 -> 300 (due 1840)
                {"hang": True},           # #4 at t=1840 -> timeout backoff 600 (due 2440)
                {"error": err_sentinel},  # #5 at t=2440 -> backoff 1200 (due 3640)
                {},                       # #6 at t=3640 -> resets consecutive_errors=0
            ],
        }
        ad = self._adapter(script)
        try:
            with _isolated_managed_check(), patch.object(claude, "USAGE_POLL_TIMEOUT", 0.2), \
                    self.assertLogs("legatuslib.claude", level="WARNING") as cm:
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
                # Poll #0 success
                s0 = await ad.usage_for_checkin()
                self.assertIsNone(s0)
                await _wait_usage_done(ad)
                s_ok = ad.rate_limits_usage()
                self.assertIsNotNone(s_ok)
                orig_measured = s_ok.measured

                # Error #1 -> +60s, prior sample measured never extended (drops at +600 MAX_AGE).
                self.now_mono += 300.0  # 1300
                await ad.usage_for_checkin()
                await _wait_usage_done(ad)
                state = self.cache.claude_usage._state("acc-1/org-1")[1]
                self.assertEqual(state.consecutive_errors, 1)
                self.assertEqual(state.next_poll_at, 1360.0)
                self.assertEqual(ad.rate_limits_usage().measured, orig_measured)

                self.now_mono += 59.0  # 1359 -> still suppressed by the 60s backoff, sample still served
                self.assertEqual((await ad.usage_for_checkin()).measured, orig_measured)
                self.assertIsNone(ad._usage_task)

                for step_dt, expected_err, expected_next in ((1.0, 2, 1540.0), (180.0, 3, 1840.0), (300.0, 4, 2440.0), (600.0, 5, 3640.0)):
                    self.now_mono += step_dt
                    await ad.usage_for_checkin()
                    await _wait_usage_done(ad)
                    self.assertEqual(state.consecutive_errors, expected_err)
                    self.assertEqual(state.next_poll_at, expected_next)

                # The errors never renewed the first sample (1840-1000>=600).
                self.assertIsNone(ad.rate_limits_usage())

                # Poll #6 succeeds -> consecutive_errors resets to 0.
                self.now_mono += 1200.0  # 3640
                await ad.usage_for_checkin()
                await _wait_usage_done(ad)
                self.assertEqual(state.consecutive_errors, 0)
                self.assertEqual(state.next_poll_at, 3940.0)
                self.assertIsNotNone(ad.rate_limits_usage())

            joined_logs = "\n".join(cm.output)
            self.assertNotIn(err_sentinel, joined_logs)
            for token in ("control_error", "rate_limits_unavailable", "invalid_usage_payload", "timeout"):
                self.assertIn(token, joined_logs)
        finally:
            await ad.close()

    async def test_unsupported_latch_status_doctor_and_in_band_continuation(self):
        trace = self.root / "unsup.jsonl"
        ad = self._adapter({"trace_file": str(trace), "get_usage_unsupported": True, "usage_sentinel": "UNSUP_SECRET"})
        try:
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            await ad.usage_for_checkin()
            await _wait_usage_done(ad)
            self.assertTrue(ad._usage_unsupported)
            self.assertEqual(ad.usage_poll_state, "unsupported")
            self.assertIsNone(ad.incompatible)
            self.assertFalse(ad.connection.closed)
            self.assertEqual(len(_usage_calls(trace)), 1)

            # Subsequent check-ins never retry get_usage.
            self.now_mono += 1000.0
            await ad.usage_for_checkin()
            self.assertIsNone(ad._usage_task)
            self.assertEqual(len(_usage_calls(trace)), 1)

            # PoolReporting diagnostic & status/doctor surface INFO ... quota unsupported, never FAIL.
            hdir = _private_dir(self.state / "sessions" / "c1")
            creds = {"principal_id": 9, "server": "http://127.0.0.1", "token": "t", "account_secret": "a" * 64}
            identity.private_json(hdir / "credentials.json", creds)
            cfg = {
                "handle": "c1", "provider": "claude", "kind": "claude", "lyra_provider": "anthropic",
                "profile_dir": self.profile, "profile_arg": None, "profile_env": None,
                "account_report": False, "quota_cmd": None, "server": "http://127.0.0.1",
            }
            pr = pool.PoolReporting(cfg, hdir, creds, self.cache)
            pr.check_membership = False
            fc = _FakeClient("c1")
            pr.exchange(fc, {"status": {"busy": False, "attached": True}}, in_band=None,
                        provider_connection=ad.connection, native_poll_state=ad.usage_poll_state)
            self.assertEqual(pr.view["quota"], "unsupported")
            self.assertIn("quota unsupported", pool.diagnostic(pr.view, now=self.now_wall))
            self.assertNotIn("FAIL", pool.diagnostic(pr.view, now=self.now_wall))

            # status & doctor both surface quota unsupported (INFO, never FAIL)
            identity.private_json(hdir / "status.json", {"phase": "idle", "pool_reporting": pr.view})
            st_out = StringIO()
            with redirect_stdout(st_out):
                health.print_status({"c1": cfg})
            self.assertIn("quota unsupported", st_out.getvalue())
            self.definition["providers"] = {
                "claude": {"kind": "claude", "command": [str(self.wrapper)], "profile_dir": str(self.profile)}
            }
            self.definition["sessions"] = [{"handle": "c1", "provider": "claude", "workspace": str(self.workspace)}]
            self.save_config()
            doc_out = StringIO()
            with _isolated_managed_check(), patch.object(claude, "doctor_preflight", return_value="ok"), \
                    redirect_stdout(doc_out):
                health.doctor()
            self.assertRegex(doc_out.getvalue(), r"INFO\tc1\tpool reporting\t.*quota unsupported")
            self.assertNotIn("FAIL\tc1\tpool reporting", doc_out.getvalue())

            # In-band rate_limit_event continues to work cleanly, returning to unsupported once expired.
            ad._on_frame(ad.connection, {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.22}})
            sample = await ad.usage_for_checkin()
            self.assertEqual(sample.metrics[0]["used_pct"], 22.0)
            self.now_mono += 600.0
            self.assertIsNone(await ad.usage_for_checkin())
            self.assertEqual(ad.usage_poll_state, "unsupported")

            # Reopening connection clears _usage_unsupported.
            await ad.close()
            with _isolated_managed_check():
                await ad.open([str(self.wrapper)], log_path=None, profile_dir=self.profile)
            self.assertFalse(ad._usage_unsupported)
            self.assertIsNone(ad.usage_poll_state)
        finally:
            await ad.close()


class IdleBoardLifecycleAndHostProbeTests(Isolated, fixture.ServerCase):
    def setUp(self):
        super().setUp()
        self.wrapper = _make_wrapper(self.root)
        self.now_mono = 1000.0
        self.wall_offset = 0.0
        self.cache = QuotaCache(clock=lambda: self.now_mono, wall=lambda: time.time() + self.wall_offset)
        self.addCleanup(self.cache.close)

    def _run_idle_board_case(self, *, host_mode):
        handle = f"claude-{'host' if host_mode else 'iso'}-{zlib.crc32(self._testMethodName.encode()):08x}"
        prof = None if host_mode else _private_dir(self.root / f"prof-{handle}")
        fake_home = _private_dir(self.root / f"home-{handle}") if host_mode else None
        acc_uuid = "acc-live-host" if host_mode else "acc-live-iso"
        if host_mode:
            (fake_home / ".claude").mkdir()
            _write_claude_account(fake_home, acc_uuid=acc_uuid, org_uuid="org-live", email="live-host@example.test")
        else:
            _write_claude_account(prof, acc_uuid=acc_uuid, org_uuid="org-live", email="live-iso@example.test")

        sentinel = "BOARD_LIVE_SENTINEL_888"
        script = {"trace_file": str(self.trace), "usage_sentinel": sentinel, "host_mode": host_mode}
        prov = {
            "kind": "claude",
            "command": [str(self.wrapper)],
            "env": {"LEGATUS_TEST_CLAUDE": json.dumps(script)},
            **({"profile": "host"} if host_mode else {"profile_dir": str(prof)}),
        }
        self.definition["teammate_policy"] = "workspace_write"
        self.definition["providers"] = {"claude": prov}
        self.definition["sessions"] = [{"handle": handle, "provider": "claude", "workspace": str(self.workspace)}]
        self.save_config()

        o = self.owner()
        st, inv = o.call("POST", "/api/v1/admin/invites", {"handle": handle})
        self.assertEqual(st, 200)
        self.cli("join", handle, "--invite", "-", stdin=inv["code"] + "\n")
        pid = store.read_json(store.creds_path(handle))["principal_id"]
        pool_id = self.seed_legacy_pool("anthropic", f"Pool-{handle}", reporter_principal_id=pid, member_pids=[pid])
        if not host_mode:
            cfg_row = config.load()[1][handle]

        async def exercise_idle():
            cm_home = patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}) if host_mode else nullcontext()
            with cm_home, _isolated_managed_check():
                worker = Session(cfg_row, asyncio.Event(), quota_cache=self.cache)
                try:
                    # 1. Cold-start idle: connect() opens child eagerly with zero incoming messages and schedules poll.
                    await asyncio.wait_for(worker.connect(), 10)
                    self.assertIsNotNone(worker.adapter.connection)
                    self.assertFalse(worker.adapter.connection.closed)
                    await _wait_usage_done(worker.adapter)
                    self.assertGreaterEqual(len(_usage_calls(self.trace)), 1)
                    self.assertEqual(_user_turns(self.trace), [])

                    # Next periodic check-in delivers fresh sample to board within interval.
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertTrue(worker.pool.view.get("accepted_usage"), worker.pool.view)
                    self.assertEqual(worker.pool.view.get("usage_pool_id"), pool_id)
                    row = self.app.db.one("SELECT usage FROM pools WHERE id=?", (pool_id,))
                    usage = json.loads(row["usage"])
                    self.assertEqual([m["name"] for m in usage["metrics"]], ["5-hour window", "Weekly window"])
                    self.assertNotIn(sentinel, row["usage"])
                    self.assertNotIn(sentinel, json.dumps(worker.status))

                    # 2. Restart lifecycle while idle: restart_provider() + connect() opens child eagerly again,
                    #    and advancing past 300s delivers a fresh sample with zero model turns.
                    before_calls = len(_usage_calls(self.trace))
                    worker.request_restart()
                    await asyncio.wait_for(worker.restart_provider(), 10)
                    self.now_mono += 305.0
                    self.wall_offset += 305.0
                    await asyncio.wait_for(worker.connect(), 10)
                    await _wait_usage_done(worker.adapter)
                    self.assertGreater(len(_usage_calls(self.trace)), before_calls)
                    self.assertEqual(_user_turns(self.trace), [])
                    await asyncio.wait_for(worker.beat(False), 5)
                    self.assertTrue(worker.pool.view.get("accepted_usage"))
                    row2 = self.app.db.one("SELECT usage FROM pools WHERE id=?", (pool_id,))
                    self.assertEqual([m["name"] for m in json.loads(row2["usage"])["metrics"]], ["5-hour window", "Weekly window"])
                    self.assertNotIn(sentinel, row2["usage"])

                    if os.name == "posix":
                        sdir = self.state / "sessions" / handle
                        self.assertEqual(stat.S_IMODE(sdir.lstat().st_mode) & 0o077, 0)
                        for fname in ("status.json", "credentials.json", "account-binding.json", "claude-session.json"):
                            fpath = sdir / fname
                            if fpath.exists():
                                self.assertEqual(stat.S_IMODE(fpath.lstat().st_mode) & 0o077, 0, fpath)
                finally:
                    await worker.disconnect()

        if host_mode:
            with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
                cfg_row = config.load()[1][handle]
                asyncio.run(exercise_idle())
        else:
            asyncio.run(exercise_idle())

    def test_idle_cold_start_and_restart_isolated_and_host_board_acceptance(self):
        self._run_idle_board_case(host_mode=False)
        self.trace.unlink(missing_ok=True)
        self._run_idle_board_case(host_mode=True)

    def test_host_mode_claude_probe_and_private_modes(self):
        fake_home = _private_dir(self.root / "probe-fake-home")
        (fake_home / ".claude").mkdir()
        _write_claude_account(fake_home, acc_uuid="probe-acc", org_uuid="probe-org", email="probe@example.test")
        sentinel = "HOST_PROBE_SENTINEL_777"
        self.definition["teammate_policy"] = "workspace_write"
        self.definition["providers"] = {
            "claude": {
                "kind": "claude",
                "command": [str(self.wrapper)],
                "profile": "host",
                "env": {
                    "LEGATUS_TEST_CLAUDE": json.dumps({"host_mode": True}),
                    "PROBE_SENTINEL": sentinel,
                },
            }
        }
        self.definition["sessions"] = [{"handle": "claude-probe-host", "provider": "claude", "workspace": str(self.workspace)}]
        self.save_config()

        out, err = StringIO(), StringIO()
        with patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}), _isolated_managed_check():
            cfg_probe = config.validate(self.definition)["claude-probe-host"]
            with redirect_stdout(out), redirect_stderr(err):
                code = asyncio.run(probe.exercise(self.state, cfg_probe, show_unknown=True, timeout=10))
        self.assertEqual(code, 2, out.getvalue())
        summary = json.loads(out.getvalue().splitlines()[0])
        self.assertTrue(summary["complete"], summary)
        self.assertEqual(summary["steps"]["usage"], "ok")
        self.assertEqual(summary["usage_metrics"], ["5-hour window", "Weekly window"])
        run_path = probe.run_path(self.state, cfg_probe["provider"], summary["run_id"])
        run_data = store.read_json(run_path)
        self.assertNotIn("in/control_response/get_usage", run_data["shape"]["paths"])
        raw_run = run_path.read_text(encoding="utf-8")
        for forbidden in (sentinel, "rate_limits_available", "five_hour", "seven_day", "model_scoped",
                          "utilization_precise", "resets_at", "behaviors", "extra_usage", "sess-internal"):
            self.assertNotIn(forbidden, raw_run + out.getvalue() + err.getvalue())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(run_path.lstat().st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(run_path.parent.lstat().st_mode) & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
