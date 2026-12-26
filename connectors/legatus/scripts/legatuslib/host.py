"""Session workers and owner-local control. Only the host holding the lock binds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import asyncio
import hmac
import inspect
import json
import os
import secrets
import signal
import socket
import threading
import time

from .config import DEFAULT_DRAIN_SECONDS, auto_upgrade_config, check_private, config_path, read_host, stat_host_file, validate
from .connector import store
from .host_metrics import HostMetricsCache
from .local_pool import LocalPoolCache
from .session import Session
from .quota import QuotaCache
from .watchdog import WatchdogCoordinator


@contextmanager
def exclusive(path):
    f = path.open("a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                if not f.tell():
                    f.write(b"0")
                    f.flush()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("another host operation already holds the lock") from None
        yield
    finally:
        f.close()


def request(root, command, handle=None):
    connect_timeout = 1 if command == "identify" else 5
    if os.name == "nt":
        check_private(root / "control.json")
        addr = store.read_json(root / "control.json") or {}
        if "port" not in addr:
            raise ValueError("host is offline")
        sock = socket.create_connection(("127.0.0.1", addr["port"]), timeout=connect_timeout)
        token = addr["token"]
    else:
        check_private(root / "control.sock", control_socket=True)
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(connect_timeout)
        try:
            sock.connect(str(root / "control.sock"))
        except BaseException:
            sock.close()
            raise
        token = ""
    with sock:
        sock.settimeout(1 if command == "identify" else 25)
        sock.sendall((json.dumps(dict(command=command, handle=handle, token=token)) + "\n").encode())
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline(4096))


async def run(root, configs, once=False, selection=None, *, service_managed=False, watchdog_cancel=None):
    with exclusive(root / "host.lock"):
        started = time.monotonic()
        stop = asyncio.Event()
        claim_paused = asyncio.Event()
        loop = asyncio.get_running_loop()
        seconds = next(iter(configs.values()), {}).get("drain_seconds", DEFAULT_DRAIN_SECONDS)
        deadline = None
        timer = None
        forcing = False
        stop_requested = False
        cleanup = set()

        def force_due(at=None):
            return deadline is not None and (time.monotonic() if at is None else at) >= deadline

        quota_cache = QuotaCache()
        metrics_cache = HostMetricsCache()
        metrics_cache.get(refresh=True)
        local_pool_cache = LocalPoolCache()
        for cfg in configs.values():
            if cfg.get("local_pool"):
                local_pool_cache.get(cfg["local_pool"], refresh=True)
        watchdog_coordinator = WatchdogCoordinator(sibling_configs=configs)
        heartbeat_executor = ThreadPoolExecutor(
            max_workers=max(2, min(8, len(configs) or 2)),
            thread_name_prefix="legatus-hb",
        )
        try:
            session_params = inspect.signature(Session).parameters
            accepts_hb_exec = (
                "heartbeat_executor" in session_params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in session_params.values())
            )
            accepts_upgrade_hooks = (
                ("claim_paused" in session_params and "on_checkin" in session_params)
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in session_params.values())
            )
            accepts_watchdog_coordinator = (
                "watchdog_coordinator" in session_params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in session_params.values())
            )
        except (TypeError, ValueError):
            accepts_hb_exec = False
            accepts_upgrade_hooks = False
            accepts_watchdog_coordinator = False
        from .release import running_release
        release_info = running_release(root, selection)        # Task #264: reported at check-in, None from a checkout
        try:
            accepts_release = "connector_release" in inspect.signature(Session).parameters
        except (TypeError, ValueError):
            accepts_release = False
        try:
            raw_host = read_host()
        except (OSError, ValueError):
            raw_host = {}
        from .auto_upgrade import AutoUpgradeCoordinator
        settings_path = config_path()
        settings_stat = stat_host_file(settings_path)
        upgrade_cfg = auto_upgrade_config(raw_host)
        sessions = {}
        coordinator = AutoUpgradeCoordinator(
            root, settings_path, upgrade_cfg, sessions, release_info,
            service_managed=service_managed, claim_paused=claim_paused, stop_event=stop,
        )
        for h, cfg in configs.items():
            meta = cfg.get("_host_config_meta")
            if isinstance(meta, dict) and meta.get("config_file") is None and settings_stat is not None:
                cfg = {**cfg, "_host_config_meta": {**meta, "config_file": settings_path, "config_stat": settings_stat}}
            sessions[h] = Session(
                cfg, stop, force_due=force_due, quota_cache=quota_cache, metrics_cache=metrics_cache,
                **({"connector_release": release_info} if accepts_release else {}),
                **({"heartbeat_executor": heartbeat_executor} if accepts_hb_exec else {}),
                **({"claim_paused": claim_paused, "on_checkin": coordinator.on_checkin} if accepts_upgrade_hooks else {}),
                **({"local_pool_cache": local_pool_cache} if cfg.get("local_pool") else {}),
                **({"watchdog_coordinator": watchdog_coordinator}
                   if accepts_watchdog_coordinator else {}),
            )

        def force():
            nonlocal forcing, deadline, timer
            if not forcing:
                now = time.monotonic()
                deadline = now if deadline is None else min(deadline, now)
                forcing = True
                if timer is not None:
                    timer.cancel()
                    timer = None
                for worker in sessions.values():
                    cleanup.add(loop.create_task(worker.interrupt("shutdown")))

        def start_drain():
            nonlocal deadline, timer
            if deadline is not None or forcing:
                return
            deadline = time.monotonic() + seconds
            stop.set()
            timer = loop.call_later(seconds, force)
            for worker in sessions.values():
                worker.save(phase="draining")
                cleanup.add(loop.create_task(worker.announce_draining()))

        def request_stop():
            nonlocal stop_requested
            stop_requested = True
            if stop.is_set():
                force()
                return
            start_drain()
        token = secrets.token_urlsafe(32) if os.name == "nt" else ""
        path = root / ("control.json" if os.name == "nt" else "control.sock")
        clients = set()
        serving = None

        async def control(reader, writer):
            clients.add(asyncio.current_task())
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=2)
                data = json.loads(line)
                ok = False
                reply = {}
                if isinstance(data, dict) and hmac.compare_digest(str(data.get("token", "")), token):
                    if data.get("command") == "identify":
                        writer.write((json.dumps({"ok": serving is not None, **(serving or {})}) + "\n").encode())
                        await writer.drain()
                        return
                    if data.get("command") == "stop":
                        request_stop()
                        ok = True
                    elif data.get("command") == "auto-compact" and data.get("handle") in sessions:
                        handle = data["handle"]
                        cfg = validate(read_host())[handle]
                        sessions[handle].compaction.set_policy(cfg["auto_compact_pct"], cfg["auto_compact_revision"])
                        ok = True
                    elif data.get("command") == "inspect" and data.get("handle") in sessions:
                        worker = sessions[data["handle"]]
                        conn = worker.adapter.connection
                        profile = (
                            "host"
                            if worker.cfg.get("kind") == "claude" and worker.cfg.get("profile") == "host"
                            else str(worker.cfg["profile_dir"] or "")
                        )
                        reply = dict(compaction=worker.compaction.state(), uptime=int(time.monotonic() - started), context_pct=worker.context_pct,
                                     attached=bool(conn and not conn.closed), provider=worker.cfg["provider"],
                                     profile=profile, verified_at=worker.profile_verified_at,
                                     **worker.status)
                        ok = True
                    elif data.get("command") == "interrupt" and data.get("handle") in sessions:
                        ok = await sessions[data["handle"]].interrupt()
                    elif data.get("command") == "restart" and data.get("handle") in sessions:
                        sessions[data["handle"]].request_restart()
                        ok = True
                    elif data.get("command") == "auto-upgrade":
                        reply = coordinator.snapshot()
                        ok = True
                writer.write((json.dumps({"ok": ok, **reply}) + "\n").encode())
                await writer.drain()
            except (ValueError, OSError, TypeError, asyncio.TimeoutError):
                pass
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                finally:
                    clients.discard(asyncio.current_task())

        if os.name == "nt":
            if path.exists():
                check_private(path)
            server = await asyncio.start_server(control, "127.0.0.1", 0, limit=4096, start_serving=False)
        else:
            if os.path.lexists(path):
                check_private(path, control_socket=True)
                path.unlink()
            server = await asyncio.start_unix_server(control, str(path), limit=4096, start_serving=False)
        previous = {}
        tasks = []
        try:
            if os.name == "nt":
                endpoint = {"port": server.sockets[0].getsockname()[1], "token": token}
                store.atomic_write_bytes(path, json.dumps(endpoint).encode(), private_acl=True)
            else:
                path.chmod(0o600)
                check_private(path, control_socket=True)
            if threading.current_thread() is threading.main_thread():
                for sig in (signal.SIGTERM, signal.SIGINT):
                    previous[sig] = signal.signal(sig, lambda *_: loop.call_soon_threadsafe(request_stop))
            await server.start_serving()
            from .release import announce_serving
            serving = announce_serving(root, selection, watchdog_cancel=watchdog_cancel)
            coordinator.on_serving(serving)
            if coordinator.rollback_exit_requested:
                start_drain()
            tasks = [asyncio.create_task(session.run(once)) for session in sessions.values()]
            async def monitor_canaries():
                from . import canary
                while not stop.is_set():
                    try:
                        canary.tick(root, sessions)
                    except (OSError, ValueError, KeyError, TypeError):
                        print("canary: local state error; rollout remains pending")
                    await asyncio.sleep(1)
            monitor = asyncio.create_task(monitor_canaries())
            cleanup.add(monitor)
            if not once:
                async def monitor_auto_upgrade():
                    while not stop.is_set():
                        try:
                            await coordinator.tick()
                        except Exception as exc:
                            print(f"auto-upgrade: local tick error ({type(exc).__name__})")
                        if coordinator.rollback_exit_requested:
                            start_drain()
                            break
                        await asyncio.sleep(1)
                cleanup.add(asyncio.create_task(monitor_auto_upgrade()))
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for session, result in zip(sessions.values(), results):
                if isinstance(result, Exception):
                    session.save(phase="stopped", message_id=None, last_error=type(result).__name__)
            if coordinator.rollback_exit_requested:
                return False
            if any(isinstance(result, BaseException) for result in results):
                return False
            if not once and stop_requested:
                return True
            return all(result is True for result in results)
        finally:
            coordinator.close()
            quota_cache.close()
            metrics_cache.close()
            local_pool_cache.close()
            if timer is not None:
                timer.cancel()
            stop.set()
            server.close()
            await server.wait_closed()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*clients, *cleanup, return_exceptions=True)
            heartbeat_executor.shutdown(wait=False)
            for sig, old in previous.items():
                signal.signal(sig, old)
            path.unlink(missing_ok=True)
            (root / "serving.json").unlink(missing_ok=True)
