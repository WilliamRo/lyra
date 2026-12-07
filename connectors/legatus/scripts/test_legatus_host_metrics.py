"""Unit and loopback tests for shared 60s background host_metrics on Legatus check-ins."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from legatuslib import config, host, host_metrics, session as session_mod
from legatuslib.connector import model_adapter, store, telemetry
from legatuslib.session import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "server" / "tests"))
import test_server as fixture
from lyra_server import registry


def sample_metrics(**overrides):
    data = {
        "os": "Linux",
        "arch": "x86_64",
        "cpu_count": 4,
        "ip": "10.0.0.5",
        "disk_total_gb": 100.0,
        "disk_free_gb": 60.0,
        "disk_used_pct": 40.0,
        "mem_total_gb": 16.0,
        "mem_used_gb": 8.0,
        "mem_free_gb": 8.0,
        "mem_used_pct": 50.0,
        "uptime_sec": 12345.0,
    }
    data.update(overrides)
    return data


class HostMetricsCacheTests(unittest.TestCase):
    def test_shared_cache_60s_ttl_shallow_copy_and_expiry(self):
        now = [100.0]
        calls = []

        def sampler():
            calls.append(now[0])
            return sample_metrics(uptime_sec=1000.0 + len(calls))

        cache = host_metrics.HostMetricsCache(sampler=sampler, clock=lambda: now[0])
        # Cold read kicks off one background refresh and returns None immediately.
        self.assertIsNone(cache.get())
        self.assertTrue(cache.wait(5))
        self.assertEqual(len(calls), 1)

        first = cache.get()
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["uptime_sec"], 1001.0)
        # Mutating caller's copy must not corrupt the shared cache.
        first["os"] = "Tampered"
        now[0] = 159.9
        second = cache.get()
        self.assertEqual(len(calls), 1)
        self.assertEqual(second["os"], "Linux")
        self.assertEqual(second["uptime_sec"], 1001.0)

        # After 60s TTL expiry, get() returns the warm sample immediately and refreshes in background.
        now[0] = 160.0
        warming = cache.get()
        self.assertEqual(warming["uptime_sec"], 1001.0)
        self.assertTrue(cache.wait(5))
        self.assertEqual(len(calls), 2)
        third = cache.get()
        self.assertEqual(third["uptime_sec"], 1002.0)

    def test_shared_cache_deep_copies_nested_disk_volumes_and_gpus(self):
        now = [200.0]
        source = sample_metrics(
            disk_volumes=[
                {"label": "C:", "total_gb": 476.0, "free_gb": 120.0, "used_pct": 74.8},
                {"label": "D:", "total_gb": 1863.0, "free_gb": 900.0, "used_pct": 51.7},
            ],
            gpus=[
                {"name": "RTX 5090", "util_pct": 42.0, "vram_used_gb": 18.5, "vram_total_gb": 31.8, "vram_used_pct": 58.2},
            ],
        )
        cache = host_metrics.HostMetricsCache(sampler=lambda: source, clock=lambda: now[0])
        self.assertIsNone(cache.get())
        self.assertTrue(cache.wait(5))

        # Mutating the sampler's original nested objects must not corrupt the cache.
        source["disk_volumes"][0]["label"] = "Z:"
        source["gpus"][0]["name"] = "MutatedSource"

        first = cache.get()
        self.assertEqual(first["disk_volumes"][0]["label"], "C:")
        self.assertEqual(first["gpus"][0]["name"], "RTX 5090")

        # Mutating a caller's returned nested lists/dicts must not corrupt subsequent reads.
        first["disk_volumes"][0]["used_pct"] = 99.9
        first["disk_volumes"].append({"label": "E:", "total_gb": 10.0, "free_gb": 1.0, "used_pct": 90.0})
        first["gpus"][0]["util_pct"] = 100.0
        first["gpus"].append({"name": "Injected"})

        second = cache.get()
        self.assertEqual(len(second["disk_volumes"]), 2)
        self.assertEqual(second["disk_volumes"][0]["used_pct"], 74.8)
        self.assertEqual(len(second["gpus"]), 1)
        self.assertEqual(second["gpus"][0]["util_pct"], 42.0)

    def test_single_flight_background_probe_is_nonblocking_for_all_callers(self):
        now = [0.0]
        calls = 0
        entered = threading.Event()
        release = threading.Event()

        def slow_sampler():
            nonlocal calls
            calls += 1
            entered.set()
            release.wait(timeout=5)
            return sample_metrics(mem_used_pct=42.0)

        cache = host_metrics.HostMetricsCache(sampler=slow_sampler, clock=lambda: now[0])
        # Kick off cold probe; returns immediately while sampler stays held.
        self.assertIsNone(cache.get(refresh=True))
        self.assertTrue(entered.wait(timeout=5))

        # Concurrent refresh=True and refresh=False callers all return immediately without spawning extra probes.
        barrier = threading.Barrier(6)
        results = []
        errors = []

        def worker(refresh):
            try:
                barrier.wait(timeout=5)
                results.append(cache.get(refresh=refresh))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i % 2 == 0,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2)
            self.assertFalse(t.is_alive(), "cache.get() blocked while sampler was held")
        self.assertEqual(errors, [])
        self.assertEqual(results, [None] * 6)
        self.assertEqual(calls, 1)

        release.set()
        self.assertTrue(cache.wait(5))
        self.assertEqual(cache.get()["mem_used_pct"], 42.0)

    def test_fail_soft_backoff_throttled_warning_and_staleness_cap(self):
        now = [10.0]
        state = {"fail": False}
        calls = 0

        def flaky():
            nonlocal calls
            calls += 1
            if state["fail"]:
                raise RuntimeError("sysctl unavailable")
            return sample_metrics(mem_used_pct=33.0)

        cache = host_metrics.HostMetricsCache(sampler=flaky, clock=lambda: now[0],
                                              ttl=60.0, max_stale=300.0, warn_interval=300.0)
        self.assertIsNone(cache.get())
        self.assertTrue(cache.wait(5))
        self.assertEqual(cache.get()["mem_used_pct"], 33.0)
        self.assertEqual(calls, 1)

        # Expire TTL and fail: keep bounded stale sample, log once, back off for TTL.
        state["fail"] = True
        now[0] = 75.0
        with self.assertLogs("legatuslib.host_metrics", level="WARNING") as logs:
            self.assertEqual(cache.get()["mem_used_pct"], 33.0)
            self.assertTrue(cache.wait(5))
            self.assertEqual(calls, 2)
            # Within retry backoff window, sampler is not hammered.
            now[0] = 100.0
            self.assertEqual(cache.get()["mem_used_pct"], 33.0)
            self.assertEqual(calls, 2)
            # After retry backoff (still within warn_interval and max_stale), probes once more without duplicate warning.
            now[0] = 140.0
            self.assertEqual(cache.get()["mem_used_pct"], 33.0)
            self.assertTrue(cache.wait(5))
            self.assertEqual(calls, 3)
            self.assertEqual(len(logs.output), 1)
            # Past max_stale (10 + 300 = 310), stale sample is dropped cleanly.
            now[0] = 315.0
            self.assertIsNone(cache.get())
            self.assertTrue(cache.wait(5))
            self.assertEqual(calls, 4)

        # Past warn_interval (75 + 300 = 375), warning logs again on failure.
        now[0] = 380.0
        with self.assertLogs("legatuslib.host_metrics", level="WARNING") as logs2:
            self.assertIsNone(cache.get())
            self.assertTrue(cache.wait(5))
            self.assertEqual(len(logs2.output), 1)

        # Non-dict malformed return is treated as fail-soft and never emitted.
        bad_cache = host_metrics.HostMetricsCache(sampler=lambda: ["bad"], clock=lambda: now[0])
        with self.assertLogs("legatuslib.host_metrics", level="WARNING"):
            self.assertIsNone(bad_cache.get())
            self.assertTrue(bad_cache.wait(5))
            self.assertIsNone(bad_cache.get())


class SessionHostMetricsTests(fixture.ServerCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.state = self.root / "state"
        self.config_path = self.root / "host.json"
        self.old_env = {k: os.environ.get(k) for k in ("LYRA_LEGATUS_STATE_DIR", "LYRA_LEGATUS_CONFIG")}
        os.environ["LYRA_LEGATUS_STATE_DIR"] = str(self.state)
        os.environ["LYRA_LEGATUS_CONFIG"] = str(self.config_path)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _join_fresh(self, handles):
        owner = self.owner()
        doc = {
            "server": self.base,
            "workspaces": [str(self.workspace)],
            "providers": {"agy": {"command": [sys.executable, "-c", "pass"]}},
            "sessions": [{"handle": h, "provider": "agy", "workspace": str(self.workspace)} for h in handles],
        }
        store.atomic_write_bytes(self.config_path, json.dumps(doc).encode(), private_acl=True)
        _, configs = config.load(migrate=True)
        pids = {}
        for h in handles:
            status, invite = owner.call("POST", "/api/v1/admin/invites", {"handle": h})
            self.assertEqual(status, 200, invite)
            pids[h] = session_mod.join(configs[h], invite["code"])
        return owner, pids, configs

    def test_fresh_legatus_join_and_checkin_populates_board_machines_row(self):
        expected_host = "legatus-only-host-134"
        with patch.object(socket, "gethostname", return_value=expected_host):
            owner, pids, configs = self._join_fresh(["fresh-legatus"])
            now = [500.0]
            threads_seen = []

            def probe():
                threads_seen.append(threading.current_thread().ident)
                return telemetry.host_metrics()

            shared = host_metrics.HostMetricsCache(sampler=probe, clock=lambda: now[0])

            async def exercise():
                loop_tid = threading.current_thread().ident
                w = Session(configs["fresh-legatus"], asyncio.Event(), metrics_cache=shared)
                # Session.presence() carries top-level host and never invokes sampler() synchronously.
                pres = w.presence(True, False)
                self.assertEqual(pres["host"], expected_host)
                self.assertNotIn("host_metrics", pres)
                self.assertEqual(threads_seen, [])

                # First check-in triggers background probe without blocking; once ready, next check-in publishes metrics.
                await w.checkin(pres)
                self.assertTrue(shared.wait(5))
                self.assertEqual(len(threads_seen), 1)
                self.assertNotEqual(threads_seen[0], loop_tid)
                await w.checkin(w.presence(True, False))
                self.assertEqual(len(threads_seen), 1)

            asyncio.run(exercise())

            # Verify board().hosts (Machines view) has a populated row for the freshly joined Legatus-only host.
            status, board = owner.call("GET", "/api/v1/board")
            self.assertEqual(status, 200, board)
            rows = [row for row in board["hosts"] if row["host"] == expected_host]
            self.assertEqual(len(rows), 1, board["hosts"])
            row = rows[0]
            self.assertEqual(row["online_count"], 1)
            self.assertEqual(row["agent_ids"], [pids["fresh-legatus"]])
            expected_clean = registry.clean_host_metrics(telemetry.host_metrics())
            self.assertEqual(row["metrics"]["os"], expected_clean["os"])
            self.assertEqual(row["metrics"]["arch"], expected_clean["arch"])
            if "cpu_count" in expected_clean:
                self.assertEqual(row["metrics"]["cpu_count"], expected_clean["cpu_count"])

    def test_slow_paused_probe_never_blocks_regular_drain_or_detach_exchanges(self):
        _, pids, configs = self._join_fresh(["alpha", "beta"])
        now = [100.0]
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def held_sampler():
            nonlocal calls
            calls += 1
            entered.set()
            release.wait(timeout=10)
            return sample_metrics(mem_used_pct=55.0 + calls)

        shared = host_metrics.HostMetricsCache(sampler=held_sampler, clock=lambda: now[0])

        class LiveConn:
            closed = False

        async def noop_close():
            return None

        async def exercise():
            stop = asyncio.Event()
            a = Session(configs["alpha"], stop, metrics_cache=shared)
            b = Session(configs["beta"], stop, metrics_cache=shared)
            for w in (a, b):
                conn = LiveConn()
                w.adapter.connection = conn
                w.adapter.close = noop_close
                w.catalog_connection = conn
                w.models = model_adapter.ModelControl(w.handle, {}, discover=w.catalog, apply=w.switch,
                                                      require_target_id=True)

            # Regular check-in on alpha triggers the held probe, yet BOTH sessions' regular check-ins complete immediately.
            await asyncio.wait_for(asyncio.gather(a.checkin_model(False), b.checkin_model(False)), timeout=2.0)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertEqual(calls, 1)
            self.assertFalse(release.is_set())

            # While sampler is STILL HELD, drain announcements on both sessions complete immediately.
            stop.set()
            await asyncio.wait_for(asyncio.gather(a.announce_draining(), b.announce_draining()), timeout=2.0)
            self.assertEqual(calls, 1)
            self.assertFalse(release.is_set())

            # While sampler is STILL HELD, detach/shutdown check-ins on both sessions complete immediately.
            await asyncio.wait_for(asyncio.gather(a.disconnect(), b.disconnect()), timeout=2.0)
            self.assertEqual(calls, 1)
            self.assertFalse(release.is_set())

            # Cold cache during held probe cleanly omitted host_metrics without stalling.
            for h in ("alpha", "beta"):
                view = self.app.presence_view(pids[h])
                self.assertEqual(view["host_metrics"], {})
                self.assertEqual(view["status"].get("attached"), False)

            # Release the held probe, then verify subsequent regular check-in publishes the cached metrics,
            # and a paused refresh after TTL expiry still serves the bounded-age cached sample immediately.
            release.set()
            self.assertTrue(shared.wait(5))
            stop.clear()
            for w in (a, b):
                conn = LiveConn()
                w.adapter.connection = conn
                w.catalog_connection = conn
            await asyncio.wait_for(asyncio.gather(a.checkin_model(False), b.checkin_model(False)), timeout=2.0)
            self.assertEqual(calls, 1)
            for h in ("alpha", "beta"):
                self.assertEqual(self.app.presence_view(pids[h])["host_metrics"]["mem_used_pct"], 56.0)

            # Expire TTL and hold the second probe: regular, drain, and detach still complete immediately with warm sample.
            entered.clear()
            release.clear()
            now[0] = 170.0
            await asyncio.wait_for(a.checkin_model(False), timeout=2.0)
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertEqual(calls, 2)
            self.assertEqual(self.app.presence_view(pids["alpha"])["host_metrics"]["mem_used_pct"], 56.0)
            stop.set()
            await asyncio.wait_for(a.announce_draining(), timeout=2.0)
            await asyncio.wait_for(a.disconnect(), timeout=2.0)
            self.assertEqual(self.app.presence_view(pids["alpha"])["host_metrics"]["mem_used_pct"], 56.0)
            release.set()
            self.assertTrue(shared.wait(5))

        try:
            asyncio.run(exercise())
        finally:
            release.set()
            shared.wait(5)

    def test_sampler_exception_leaves_heartbeats_uninterrupted(self):
        _, pids, configs = self._join_fresh(["resilient"])
        cache = host_metrics.HostMetricsCache(sampler=Mock(side_effect=OSError("disk stat failed")))

        async def exercise():
            w = Session(configs["resilient"], asyncio.Event(), metrics_cache=cache)
            with self.assertLogs("legatuslib.host_metrics", level="WARNING"):
                answer = await w.checkin(w.presence(True, False))
                self.assertTrue(cache.wait(5))
            self.assertIn("ok", answer)
            answer2 = await w.checkin(w.presence(True, False))
            self.assertIn("ok", answer2)

        asyncio.run(exercise())
        view = self.app.presence_view(pids["resilient"])
        self.assertTrue(view["online"])
        self.assertEqual(view["host_metrics"], {})

    def test_draining_and_detach_checkins_do_not_start_probe(self):
        _, pids, configs = self._join_fresh(["drainable"])
        sampler = Mock(return_value=sample_metrics())
        cache = host_metrics.HostMetricsCache(sampler=sampler)

        async def exercise():
            stop = asyncio.Event()
            w = Session(configs["drainable"], stop, metrics_cache=cache)
            await w.checkin(w.presence(False, False))
            self.assertEqual(sampler.call_count, 0)
            stop.set()
            draining_payload = w.presence(True, True)
            self.assertEqual(draining_payload["status"].get("gate"), "draining")
            await w.checkin(draining_payload)
            self.assertEqual(sampler.call_count, 0)

        asyncio.run(exercise())
        view = self.app.presence_view(pids["drainable"])
        self.assertTrue(view["online"])
        self.assertEqual(view["host_metrics"], {})

    def test_host_run_shares_single_metrics_cache_and_closes_without_blocking(self):
        _, _, configs = self._join_fresh(["one", "two"])
        captured = []
        entered = threading.Event()
        release = threading.Event()

        def slow_probe():
            entered.set()
            release.wait(timeout=5)
            return sample_metrics()

        class StubSession:
            def __init__(self, cfg, stop, *, force_due=None, quota_cache=None, metrics_cache=None):
                self.cfg = cfg
                self.stop = stop
                self.metrics_cache = metrics_cache
                captured.append(metrics_cache)

            async def run(self, once=False):
                return True

        try:
            with patch.object(host, "Session", StubSession), \
                 patch.object(telemetry, "host_metrics", side_effect=slow_probe):
                asyncio.run(asyncio.wait_for(host.run(self.state, configs, once=True), timeout=3.0))
            self.assertEqual(len(captured), 2)
            self.assertIsInstance(captured[0], host_metrics.HostMetricsCache)
            self.assertIs(captured[0], captured[1])
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertFalse(release.is_set())
        finally:
            release.set()
            if captured:
                captured[0].wait(5)


if __name__ == "__main__":
    unittest.main()
