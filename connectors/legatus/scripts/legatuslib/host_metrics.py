"""Shared per-process 60s background-refreshed host_metrics cache for Legatus check-ins."""
import copy
import logging
import socket
import threading
import time

from .connector import telemetry

_LOG = logging.getLogger(__name__)

DEFAULT_TTL = 60.0
DEFAULT_MAX_STALE = 300.0
DEFAULT_WARN_INTERVAL = 300.0


def host_name():
    """Return the local hostname for top-level join and presence payloads."""
    try:
        name = socket.gethostname().strip()
    except OSError:
        return None
    return name or None


class HostMetricsCache:
    """Non-blocking, single-flight 60s background cache around lyralib.telemetry.host_metrics()."""

    def __init__(self, *, sampler=None, clock=time.monotonic, ttl=DEFAULT_TTL,
                 max_stale=DEFAULT_MAX_STALE, warn_interval=DEFAULT_WARN_INTERVAL):
        self.sampler = telemetry.host_metrics if sampler is None else sampler
        self.clock = clock
        self.ttl = max(0.0, float(ttl))
        self.max_stale = max(self.ttl, float(max_stale))
        self.warn_interval = max(0.0, float(warn_interval))
        self._lock = threading.Lock()
        self._sample = None
        self._sampled_at = None
        self._next_probe = None
        self._last_warn_at = None
        self._worker = None
        self._closed = False

    def _bounded_copy_locked(self, now):
        if self._sample is not None and self._sampled_at is not None:
            if (now - self._sampled_at) <= self.max_stale:
                return copy.deepcopy(self._sample)
            self._sample = None
            self._sampled_at = None
        return None

    def _run(self):
        sample = None
        error = None
        try:
            raw = self.sampler()
            if not isinstance(raw, dict):
                raise TypeError(f"host_metrics returned {type(raw).__name__}, expected dict")
            sample = copy.deepcopy(raw)
        except Exception as exc:
            error = exc
        measured_at = self.clock()
        should_warn = False
        with self._lock:
            if error is not None:
                self._next_probe = measured_at + self.ttl
                if not self._closed and (self._last_warn_at is None or (measured_at - self._last_warn_at) >= self.warn_interval):
                    self._last_warn_at = measured_at
                    should_warn = True
                self._bounded_copy_locked(measured_at)
            elif sample:
                self._sample = sample
                self._sampled_at = measured_at
                self._next_probe = measured_at + self.ttl
            else:
                self._sample = None
                self._sampled_at = None
                self._next_probe = measured_at + self.ttl
            self._worker = None
        if should_warn:
            _LOG.warning("Host metrics probe failed: %s", error)

    def get(self, *, refresh=True):
        """Start a due background refresh (if refresh=True) and return immediately.

        Never blocks on sampler() or waits for an in-flight probe. Returns a deep copy
        of the cached sample while within max_stale, or None on a cold/expired cache.
        """
        now = self.clock()
        worker = None
        with self._lock:
            due = (
                refresh
                and not self._closed
                and self._worker is None
                and (self._next_probe is None or now >= self._next_probe)
                and (self._sampled_at is None or (now - self._sampled_at) >= self.ttl)
            )
            if due:
                self._next_probe = now + self.ttl
                worker = threading.Thread(target=self._run, name="legatus-host-metrics", daemon=True)
                self._worker = worker
            result = self._bounded_copy_locked(now)
        if worker is not None:
            try:
                worker.start()
            except Exception as exc:
                should_warn = False
                with self._lock:
                    if self._worker is worker:
                        self._worker = None
                    if not self._closed and (self._last_warn_at is None or (now - self._last_warn_at) >= self.warn_interval):
                        self._last_warn_at = now
                        should_warn = True
                if should_warn:
                    _LOG.warning("Host metrics thread start failed: %s", exc)
        return result

    def wait(self, timeout=5.0):
        """Wait for any currently active background probe thread to finish (for tests)."""
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout)
            return not worker.is_alive()
        return True

    def close(self):
        """Prevent new background probes without blocking shutdown on an in-flight probe."""
        with self._lock:
            self._closed = True


SHARED_CACHE = HostMetricsCache()


def should_refresh(payload, stop=None):
    """Avoid starting a fresh probe during draining or detached/shutdown check-ins."""
    if stop is not None and stop.is_set():
        return False
    status = payload.get("status")
    return isinstance(status, dict) and status.get("attached") is True and status.get("gate") != "draining"


def attach(payload, cache=SHARED_CACHE, *, refresh=True):
    """Return payload with a deep copy of cached host_metrics when available."""
    if "host_metrics" in payload:
        return payload
    metrics = cache.get(refresh=refresh)
    if not metrics:
        return payload
    return {**payload, "host_metrics": metrics}
