"""Task #520 tests: clean exit 0 when legatus stop / SIGTERM arrives during failing check-ins."""
import asyncio
from http.client import HTTPException
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import legatus
from test_legatus_host import Isolated
from legatuslib import canary, config, host
from legatuslib.connector import LyraError, model_adapter, store
from legatuslib.jsonrpc import TransportError
from legatuslib.session import Session

SCRIPTS_DIR = Path(__file__).resolve().parent


class _DummyConn:
    closed = False

    async def close(self):
        self.closed = True


class _StopFailingBoard:
    def __init__(self, exc_factory):
        self.token = "fixture"
        self.base = ""
        self.exc_factory = exc_factory
        self.checkin_calls = 0

    def checkin(self, payload, *, timeout=15):
        self.checkin_calls += 1
        exc = self.exc_factory(self.checkin_calls, payload)
        if exc is not None:
            raise exc
        return {"ok": True, "checkin_interval_sec": 1}

    def claim(self, wait=20, limit=1, coalesce_conv=False):
        return {}

    def me(self, *, timeout=None, retries=2):
        return {"principal": {"id": 1, "handle": "agy-test"}}

    def model_catalog(self, catalog):
        return {"ok": True}

    def model_config_ack(self, *args, **kwargs):
        return {"ok": True}


class StopExitSessionTests(Isolated, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.handle = "agy-test"
        self.row = config.validate(self.definition)[self.handle]
        path = store.creds_path(self.handle)
        store.atomic_write_bytes(
            path,
            json.dumps({"server": self.row["server"], "token": "fixture"}).encode(),
            private_acl=True,
        )

    def _make_session(self, exc_factory, *, stop=None, attach=True):
        worker = Session(self.row, stop if stop is not None else asyncio.Event())
        worker.client = _StopFailingBoard(exc_factory)
        worker.client.base = self.row["server"]
        if attach:
            worker.adapter.connection = _DummyConn()
            worker.catalog_connection = worker.adapter.connection
        worker.models = model_adapter.ModelControl(
            self.handle, {}, discover=lambda _cfg: {"models": []},
            apply=lambda *a, **k: {"ok": True}, require_target_id=True,
        )
        return worker

    async def test_stop_during_failing_checkin_returns_true_across_error_types(self):
        cases = (
            ("lyra_503", lambda _n, _p: LyraError(503, "unavailable", "down")),
            ("lyra_unreachable", lambda _n, _p: LyraError(0, "unreachable", "offline")),
            ("lyra_401", lambda _n, _p: LyraError(401, "unauthorized", "revoked")),
            ("lyra_403", lambda _n, _p: LyraError(403, "forbidden", "denied")),
            ("os_error", lambda _n, _p: OSError("connection reset")),
            ("timeout_error", lambda _n, _p: TimeoutError("checkin timed out")),
            ("http_exception", lambda _n, _p: HTTPException("remote closed")),
        )
        for label, make_exc in cases:
            with self.subTest(case=label):
                loop = asyncio.get_running_loop()
                stop = asyncio.Event()

                def fail_and_stop(n, payload):
                    # Simulate legatus stop arriving while the check-in call is in flight,
                    # and also verify disconnect()'s offline check-in failing cannot crash teardown.
                    if n == 1:
                        loop.call_soon_threadsafe(stop.set)
                        time.sleep(0.05)
                    return make_exc(n, payload)

                worker = self._make_session(fail_and_stop, stop=stop)
                with patch.object(canary, "outcome") as mock_canary:
                    ok = await asyncio.wait_for(worker.run(), timeout=3.0)
                self.assertTrue(ok, f"stop during {label} check-in should unwind cleanly with True")
                self.assertEqual(worker.status["phase"], "stopped")
                mock_canary.assert_not_called()

    async def test_stop_during_provider_transport_error_returns_true(self):
        stop = asyncio.Event()
        worker = self._make_session(lambda _n, _p: None, stop=stop, attach=False)

        async def fail_connect():
            stop.set()
            raise TransportError("broken pipe")

        with patch.object(worker, "connect", side_effect=fail_connect), \
                patch.object(canary, "outcome") as mock_canary:
            ok = await asyncio.wait_for(worker.run(), timeout=3.0)
        self.assertTrue(ok)
        self.assertEqual(worker.status["phase"], "stopped")
        mock_canary.assert_not_called()

    async def test_once_mode_still_returns_false_even_if_stop_set_during_failure(self):
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()

        def fail_and_stop(n, _p):
            if n == 1:
                loop.call_soon_threadsafe(stop.set)
                time.sleep(0.05)
            return LyraError(503, "unavailable", "down")

        worker = self._make_session(fail_and_stop, stop=stop)
        self.assertFalse(await asyncio.wait_for(worker.run(once=True), timeout=3.0))

        stop2 = asyncio.Event()
        worker2 = self._make_session(lambda _n, _p: None, stop=stop2, attach=False)

        async def fail_connect():
            stop2.set()
            raise TransportError("broken")

        with patch.object(worker2, "connect", side_effect=fail_connect):
            self.assertFalse(await asyncio.wait_for(worker2.run(once=True), timeout=3.0))

    async def test_unrequested_fatal_auth_errors_still_return_false(self):
        for status_code, code in ((401, "unauthorized"), (403, "forbidden")):
            with self.subTest(status=status_code):
                worker = self._make_session(lambda _n, _p: LyraError(status_code, code, "denied"))
                ok = await asyncio.wait_for(worker.run(), timeout=3.0)
                self.assertFalse(ok)
                self.assertEqual(worker.status["last_error"], code)

    async def test_incompatible_refusal_wait_wakes_immediately_on_stop(self):
        stop = asyncio.Event()
        worker = self._make_session(lambda _n, _p: None, stop=stop, attach=False)
        worker.refusal.block("provider_incompatible")
        t0 = time.monotonic()
        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.05)
        stop.set()
        ok = await asyncio.wait_for(task, timeout=1.0)
        self.assertTrue(ok)
        self.assertLess(time.monotonic() - t0, 0.5)


class StopExitHostAndCliTests(Isolated, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.handle = "agy-test"
        config.private_directory(self.state)
        self.row = config.validate(self.definition)[self.handle]
        store.atomic_write_bytes(
            store.creds_path(self.handle),
            json.dumps({"server": self.row["server"], "token": "fixture"}).encode(),
            private_acl=True,
        )

    def test_host_stop_command_during_failing_checkin_returns_true_and_main_exits_zero(self):
        checkin_started = threading.Event()
        release_checkin = threading.Event()

        def blocking_failing_checkin(self_client, payload, *, timeout=15):
            checkin_started.set()
            release_checkin.wait(5.0)
            raise LyraError(503, "unavailable", "board maintenance")

        async def exercise():
            runner = asyncio.create_task(host.run(self.state, {self.handle: self.row}))
            try:
                self.assertTrue(await asyncio.to_thread(checkin_started.wait, 5.0))
                reply = await asyncio.to_thread(host.request, self.state, "stop")
                self.assertTrue(reply["ok"])
                release_checkin.set()
                return await asyncio.wait_for(runner, timeout=5.0)
            finally:
                release_checkin.set()
                if not runner.done():
                    runner.cancel()
                    await asyncio.gather(runner, return_exceptions=True)

        async def fake_connect(sess):
            sess.adapter.connection = _DummyConn()
            sess.catalog_connection = sess.adapter.connection
            await sess.checkin(sess.presence(True, False))

        with patch.object(Session, "connect", fake_connect), \
                patch("legatuslib.session.ACPClient.checkin", blocking_failing_checkin):
            self.assertTrue(asyncio.run(exercise()))

    def test_host_unrequested_auth_failure_and_uncaught_crash_still_return_false(self):
        async def fail_401(sess, once=False):
            return False

        async def crash_runtime(sess, once=False):
            raise RuntimeError("boom")

        with patch.object(Session, "run", fail_401):
            self.assertFalse(asyncio.run(host.run(self.state, {self.handle: self.row})))

        # Even if stop is requested, an uncaught session exception must still exit nonzero.
        entered = asyncio.Event()

        async def wait_then_crash(sess, once=False):
            entered.set()
            await sess.stop.wait()
            raise RuntimeError("boom during stop")

        async def stop_and_crash():
            runner = asyncio.create_task(host.run(self.state, {self.handle: self.row}))
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            reply = await asyncio.to_thread(host.request, self.state, "stop")
            self.assertTrue(reply["ok"])
            return await asyncio.wait_for(runner, timeout=5.0)

        with patch.object(Session, "run", wait_then_crash):
            self.assertFalse(asyncio.run(stop_and_crash()))

    def test_host_multi_session_explicit_stop_exits_zero_after_earlier_sibling_auth_exit(self):
        row2 = {**self.row, "handle": "agy-two", "state_dir": self.state / "sessions" / "agy-two"}
        store.atomic_write_bytes(
            store.creds_path("agy-two"),
            json.dumps({"server": self.row["server"], "token": "fixture"}).encode(),
            private_acl=True,
        )
        serving_ready = asyncio.Event()

        async def sibling_run(sess, once=False):
            if sess.handle == self.handle:
                return False  # earlier 401/403 revocation on one handle
            serving_ready.set()
            await sess.stop.wait()
            return True

        async def exercise():
            runner = asyncio.create_task(host.run(self.state, {self.handle: self.row, "agy-two": row2}))
            await asyncio.wait_for(serving_ready.wait(), timeout=5.0)
            reply = await asyncio.to_thread(host.request, self.state, "stop")
            self.assertTrue(reply["ok"])
            return await asyncio.wait_for(runner, timeout=5.0)

        with patch.object(Session, "run", sibling_run):
            self.assertTrue(asyncio.run(exercise()))

    def test_host_probation_rollback_still_returns_false_when_stop_set(self):
        from legatuslib import auto_upgrade

        async def wait_stop(sess, once=False):
            await sess.stop.wait()
            return True

        async def trigger_rollback(self_coord):
            self_coord.rollback_exit_requested = True
            self_coord.stop_event.set()

        with patch.object(Session, "run", wait_stop), \
                patch.object(auto_upgrade.AutoUpgradeCoordinator, "tick", trigger_rollback):
            self.assertFalse(asyncio.run(host.run(self.state, {self.handle: self.row})))

    def test_host_once_mode_returns_false_even_when_stop_requested(self):
        entered = asyncio.Event()

        async def fail_on_stop(sess, once=False):
            self.assertTrue(once)
            entered.set()
            await sess.stop.wait()
            return False

        async def exercise():
            runner = asyncio.create_task(host.run(self.state, {self.handle: self.row}, once=True))
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            reply = await asyncio.to_thread(host.request, self.state, "stop")
            self.assertTrue(reply["ok"])
            return await asyncio.wait_for(runner, timeout=5.0)

        with patch.object(Session, "run", fail_on_stop):
            self.assertFalse(asyncio.run(exercise()))

    def test_announce_draining_swallows_transient_errors_and_host_stop_exits_zero(self):
        # 1. Direct unit check: transient check-in errors during announce_draining() must not escape.
        for label, exc in (
            ("lyra_503", LyraError(503, "unavailable", "down")),
            ("os_error", OSError("connection reset")),
            ("timeout_error", TimeoutError("timed out")),
            ("http_exception", HTTPException("remote closed")),
        ):
            with self.subTest(case=label):
                async def check_direct():
                    worker = Session(self.row, asyncio.Event())
                    worker.client = _StopFailingBoard(lambda _n, _p: exc)
                    worker.adapter.connection = _DummyConn()
                    await worker.announce_draining()
                    self.assertEqual(worker.client.checkin_calls, 1)

                asyncio.run(check_direct())

        # 2. Host integration check: explicit stop triggers announce_draining(); a failing drain check-in
        #    must produce zero unhandled loop/cleanup exceptions and still exit 0 (True).
        draining_checked = threading.Event()
        serving_ready = asyncio.Event()

        def failing_drain_checkin(self_client, payload, *, timeout=15):
            draining_checked.set()
            raise OSError("network down during drain")

        async def exercise():
            loop_errors = []
            loop = asyncio.get_running_loop()
            prev_handler = loop.get_exception_handler()
            loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
            try:
                async def idle_until_stop(sess, once=False):
                    sess.adapter.connection = _DummyConn()
                    serving_ready.set()
                    await sess.stop.wait()
                    return True

                with patch.object(Session, "run", idle_until_stop), \
                        patch("legatuslib.session.ACPClient.checkin", failing_drain_checkin):
                    runner = asyncio.create_task(host.run(self.state, {self.handle: self.row}))
                    await asyncio.wait_for(serving_ready.wait(), timeout=5.0)
                    reply = await asyncio.to_thread(host.request, self.state, "stop")
                    self.assertTrue(reply["ok"])
                    ok = await asyncio.wait_for(runner, timeout=5.0)
                self.assertTrue(draining_checked.is_set())
                self.assertEqual(loop_errors, [])
                return ok
            finally:
                loop.set_exception_handler(prev_handler)

        self.assertTrue(asyncio.run(exercise()))

    def test_host_stop_during_probation_rollback_drain_forces_cleanly_and_exits_nonzero(self):
        from legatuslib import auto_upgrade

        modes = ["control", "control_before_tick_returns"]
        if os.name == "posix":
            modes.append("sigterm")
        for mode in modes:
            with self.subTest(mode=mode):
                async def exercise():
                    rollback_draining = asyncio.Event()
                    release_tick = asyncio.Event()
                    interrupted = asyncio.Event()
                    interrupt_reasons = []
                    force_due_after_interrupt = []
                    loop_errors = []
                    loop = asyncio.get_running_loop()
                    prev_handler = loop.get_exception_handler()
                    loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
                    try:
                        async def draining_session(sess, once=False):
                            # Hold open during rollback drain until force() interrupts with "shutdown".
                            await sess.stop.wait()
                            self.assertFalse(sess.force_due())
                            rollback_draining.set()
                            await asyncio.wait_for(interrupted.wait(), timeout=5.0)
                            force_due_after_interrupt.append(sess.force_due())
                            return True

                        async def fake_interrupt(sess, reason="interrupt"):
                            interrupt_reasons.append(reason)
                            interrupted.set()
                            return True

                        async def trigger_rollback(self_coord):
                            self_coord.rollback_exit_requested = True
                            self_coord.stop_event.set()
                            if mode == "control_before_tick_returns":
                                # Exercise the window where stop_event is set while deadline is still None.
                                await asyncio.wait_for(release_tick.wait(), timeout=5.0)

                        with patch.object(Session, "run", draining_session), \
                                patch.object(Session, "interrupt", fake_interrupt), \
                                patch.object(auto_upgrade.AutoUpgradeCoordinator, "tick", trigger_rollback):
                            runner = asyncio.create_task(host.run(self.state, {self.handle: self.row}))
                            await asyncio.wait_for(rollback_draining.wait(), timeout=5.0)
                            if mode in ("control", "control_before_tick_returns"):
                                reply = await asyncio.to_thread(host.request, self.state, "stop")
                                self.assertTrue(reply["ok"])
                                release_tick.set()
                            else:
                                os.kill(os.getpid(), signal.SIGTERM)
                            ok = await asyncio.wait_for(runner, timeout=5.0)
                        self.assertEqual(loop_errors, [])
                        self.assertEqual(interrupt_reasons, ["shutdown"])
                        self.assertEqual(force_due_after_interrupt, [True])
                        return ok
                    finally:
                        release_tick.set()
                        loop.set_exception_handler(prev_handler)

                self.assertFalse(asyncio.run(exercise()))

    def test_host_probation_rollback_drain_interrupts_hung_turn_after_drain_seconds_and_exits_nonzero(self):
        from legatuslib import auto_upgrade

        short_row = {**self.row, "drain_seconds": 0.15}
        for trigger_via in ("tick", "on_serving"):
            with self.subTest(trigger_via=trigger_via):
                async def exercise():
                    interrupted = asyncio.Event()
                    interrupt_reasons = []
                    force_due_timeline = []

                    async def hung_turn_session(sess, once=False):
                        await sess.stop.wait()
                        force_due_timeline.append(sess.force_due())
                        await asyncio.wait_for(interrupted.wait(), timeout=5.0)
                        force_due_timeline.append(sess.force_due())
                        return True

                    async def fake_interrupt(sess, reason="interrupt"):
                        interrupt_reasons.append(reason)
                        interrupted.set()
                        return True

                    async def tick_rollback(self_coord):
                        self_coord.rollback_exit_requested = True
                        self_coord.stop_event.set()

                    def on_serving_rollback(self_coord, serving):
                        self_coord.rollback_exit_requested = True
                        self_coord.stop_event.set()

                    patches = [
                        patch.object(Session, "run", hung_turn_session),
                        patch.object(Session, "interrupt", fake_interrupt),
                    ]
                    if trigger_via == "tick":
                        patches.append(patch.object(auto_upgrade.AutoUpgradeCoordinator, "tick", tick_rollback))
                    else:
                        patches.append(patch.object(auto_upgrade.AutoUpgradeCoordinator, "on_serving", on_serving_rollback))

                    t0 = time.monotonic()
                    with patches[0], patches[1], patches[2]:
                        ok = await asyncio.wait_for(host.run(self.state, {self.handle: short_row}), timeout=5.0)
                    elapsed = time.monotonic() - t0
                    self.assertGreaterEqual(elapsed, 0.1)
                    self.assertLess(elapsed, 2.0)
                    self.assertEqual(interrupt_reasons, ["shutdown"])
                    self.assertEqual(force_due_timeline, [False, True])
                    return ok

                self.assertFalse(asyncio.run(exercise()))

    def test_host_probation_rollback_drain_allows_quick_turn_to_finish_before_exiting_nonzero(self):
        from legatuslib import auto_upgrade

        grace_row = {**self.row, "drain_seconds": 5}

        async def exercise():
            interrupt_reasons = []
            force_due_on_finish = []
            finished_cleanly = False

            async def quick_turn_session(sess, once=False):
                nonlocal finished_cleanly
                await sess.stop.wait()
                await asyncio.sleep(0.05)
                force_due_on_finish.append(sess.force_due())
                finished_cleanly = True
                return True

            async def fake_interrupt(sess, reason="interrupt"):
                interrupt_reasons.append(reason)
                return True

            async def tick_rollback(self_coord):
                self_coord.rollback_exit_requested = True
                self_coord.stop_event.set()

            t0 = time.monotonic()
            with patch.object(Session, "run", quick_turn_session), \
                    patch.object(Session, "interrupt", fake_interrupt), \
                    patch.object(auto_upgrade.AutoUpgradeCoordinator, "tick", tick_rollback):
                ok = await asyncio.wait_for(host.run(self.state, {self.handle: grace_row}), timeout=5.0)
            elapsed = time.monotonic() - t0
            self.assertTrue(finished_cleanly)
            self.assertEqual(interrupt_reasons, [])
            self.assertEqual(force_due_on_finish, [False])
            self.assertLess(elapsed, 2.0)
            return ok

        self.assertFalse(asyncio.run(exercise()))

    def test_cli_legatus_stop_and_sigterm_exit_zero_during_failing_checkin_and_bad_config_exits_nonzero(self):
        # Bad config must still exit nonzero.
        bad_cfg = self.root / "bad-host.json"
        store.atomic_write_bytes(bad_cfg, b"{not valid json", private_acl=True)
        with patch.dict(os.environ, {"LYRA_LEGATUS_CONFIG": str(bad_cfg)}):
            self.assertEqual(legatus.main(["run"]), 1)

        # Real subprocess: legatus.main(["run"]) exits 0 when stopped via legatus stop (and SIGTERM on POSIX)
        # while check-in is failing with LyraError(503).
        modes = ["stop"]
        if os.name == "posix":
            modes.append("sigterm")
        for mode in modes:
            with self.subTest(mode=mode):
                marker = self.root / f"checkin-hit-{mode}"
                script = (
                    "import pathlib, sys, time\n"
                    "from unittest.mock import patch\n"
                    "import legatus\n"
                    "from legatuslib.connector import LyraError\n"
                    "from legatuslib.session import Session\n"
                    "marker = pathlib.Path(sys.argv[1])\n"
                    "class DummyConn:\n"
                    "    closed = False\n"
                    "    async def close(self): self.closed = True\n"
                    "async def fake_connect(self):\n"
                    "    self.adapter.connection = DummyConn()\n"
                    "    self.catalog_connection = self.adapter.connection\n"
                    "    await self.checkin(self.presence(True, False))\n"
                    "def fail_checkin(self_client, payload, *, timeout=15):\n"
                    "    marker.touch()\n"
                    "    time.sleep(0.25)\n"
                    "    raise LyraError(503, 'unavailable', 'board down')\n"
                    "with patch.object(Session, 'connect', fake_connect), "
                    "patch('legatuslib.session.ACPClient.checkin', fail_checkin):\n"
                    "    sys.exit(legatus.main(['run']))\n"
                )
                with subprocess.Popen(
                    [sys.executable, "-B", "-c", script, str(marker)],
                    cwd=SCRIPTS_DIR,
                    env=os.environ.copy(),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ) as proc:
                    try:
                        deadline = time.monotonic() + 10
                        while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.05)
                        if not marker.exists():
                            err_out = proc.stderr.read().decode(errors="replace") if proc.poll() is not None else ""
                            self.fail(f"daemon did not reach failing check-in (rc={proc.poll()}): {err_out}")
                        if mode == "stop":
                            self.assertEqual(legatus.main(["stop"]), 0)
                        else:
                            proc.send_signal(signal.SIGTERM)
                        _, err = proc.communicate(timeout=10)
                        self.assertEqual(proc.returncode, 0, err.decode(errors="replace"))
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()


if __name__ == "__main__":
    unittest.main()
