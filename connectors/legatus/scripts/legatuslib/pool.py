"""Per-handle account admission and native quota reporting on serialized check-ins."""
import hashlib
import hmac
import inspect
import json
import os
import re
import threading
import time
from concurrent.futures import Future
from http.client import HTTPException

from .config import check_private, provider_environment
from .connector import LyraError, account, store
from .identity import private_json, secret_field
from .quota import MAX_AGE, _sample_period_ended, local_identity


REPORTER_READ_TIMEOUT = 5


def binding(path):
    try:
        check_private(path)
        with path.open(encoding="utf-8") as source:
            state = json.load(source)
    except FileNotFoundError:
        return {}
    except OSError:
        return {"phase": "invalid", "unreadable": True}
    except ValueError:
        return {"phase": "invalid"}
    if (not isinstance(state, dict) or state.get("phase") not in ("pending", "verified", "moved", "rejected")
            or type(state.get("pool")) is not int or state["pool"] <= 0 or not isinstance(state.get("key"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", state["key"])):
        return {"phase": "invalid"}
    if state["phase"] == "moved" and ("moved_to" not in state or
            state["moved_to"] is not None and type(state["moved_to"]) is not int):
        return {"phase": "invalid"}
    return state


def _accepts_kwarg(fn, name):
    target = getattr(fn, "side_effect", None)
    if callable(target):
        fn = target
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def _client_me(client, *, timeout=REPORTER_READ_TIMEOUT, retries=0):
    kwargs = {}
    if _accepts_kwarg(client.me, "timeout"):
        kwargs["timeout"] = timeout
    if _accepts_kwarg(client.me, "retries"):
        kwargs["retries"] = retries
    return client.me(**kwargs)


def _client_checkin(client, payload, *, timeout=None):
    if timeout is not None and _accepts_kwarg(client.checkin, "timeout"):
        return client.checkin(payload, timeout=timeout)
    return client.checkin(payload)


API_KEY_VARS = {"claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"), "codex": ("OPENAI_API_KEY", "CODEX_API_KEY")}


def api_key_value(cfg):
    """The API key a billing_mode "api" seat bills against, from its provider environment (an api_key_env names it for
    other kinds), or None. It is only ever hashed, never sent or stored."""
    names = ([cfg["api_key_env"]] if isinstance(cfg.get("api_key_env"), str) and cfg["api_key_env"] else []) + list(
        API_KEY_VARS.get(cfg.get("kind"), ()))
    try:
        env = provider_environment(cfg)
    except (OSError, ValueError, KeyError, TypeError):
        env = {}
    for name in names:
        value = env.get(name) or os.environ.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def api_account_key(secret, provider, api_key):
    msg = f"lyra-api-account-v1\n{provider}\n{api_key}".encode("utf-8")
    return hmac.new(bytes.fromhex(secret), msg, hashlib.sha256).hexdigest()[:32]


def current_pool_info(client, handle, *, require_reporter=False):
    try:
        response = _client_me(client, timeout=REPORTER_READ_TIMEOUT, retries=0)
        principal = response["principal"]
        if principal["handle"] == handle and "pool_id" in principal:
            value = principal["pool_id"]
            kind = principal.get("pool_kind")
            if kind not in (None, "local", "cloud", "api"):
                kind = None
            if value is None or type(value) is int and value > 0:
                if require_reporter:
                    reporter = principal.get("is_pool_reporter")
                    if type(reporter) is not bool:
                        return False, None, None
                    if not reporter:
                        return True, None, None
                return True, value, kind
    except (LyraError, OSError, HTTPException, ValueError, KeyError, TypeError):
        pass
    return False, None, None


def current_pool(client, handle, *, require_reporter=False):
    known, value, _ = current_pool_info(client, handle, require_reporter=require_reporter)
    return known, value


def start_reporter_check(client, handle):
    result = Future()

    def read():
        try:
            result.set_result(current_pool(client, handle, require_reporter=True))
        except Exception as exc:
            result.set_exception(exc)

    # A stuck resolver or transport must not keep the host process alive on exit.
    threading.Thread(target=read, name="legatus-reporter-" + handle, daemon=True).start()
    return result


class PoolReporting:
    def __init__(self, cfg, directory, creds, cache):
        self.cfg, self.cache = cfg, cache
        self.handle = cfg["handle"]
        self.creds = directory / "credentials.json"
        self.secret = secret_field(creds).get("account_secret")
        self.api_pools = False         # Task #264: the server groups API seats by key (features.api_pools at check-in)
        self.path = directory / "account-binding.json"
        self.state = binding(self.path)
        self.check_membership = True
        self.allow_unassigned_admission = False
        self._reporter_check = self._reporter_binding = None
        self._restored_until = 0
        self.view = {}

    def close(self):
        # A reconnect reuses this per-handle object. Retain the slot until its read
        # finishes, but invalidate permission to use that connection's result.
        self._reporter_binding = None

    def observe_membership(self, principal):
        """Withdraw a restored display immediately when reconnect supplies contrary evidence."""
        if self.state.get("phase") != "moved":
            return False
        old = self.state["pool"]
        observed = principal.get("pool_id", old)
        different_pool = (observed is None or type(observed) is int and observed > 0) and observed != old
        if not different_pool and principal.get("is_pool_reporter") is not False:
            return False
        self.close()
        self._restored_until = 0
        if self.view and not self.view.get("restored_reporter"):
            return False
        self.view = dict(account="moved", quota="waiting", old_pool=old,
                         moved_to=self.state["moved_to"], coverage_gap=True)
        return True

    def restored_reporter(self, client, account_id, sample, provider_connection):
        # exchange() is serialized per handle. The background read never sends a sample.
        if (self.state.get("phase") != "moved" or not account_id or not self.secret
                or account.compute_key(self.secret, self.cfg["lyra_provider"], account_id) != self.state["key"]):
            self._restored_until = 0
            self._reporter_binding = None
            return False
        if (sample is None or sample.account_id != account_id
                or not 0 <= self.cache.clock() - sample.measured < MAX_AGE):
            self._reporter_binding = None
            return False
        expected = (self.state["pool"], self.state["key"], provider_connection)
        check = self._reporter_check
        if check is not None:
            if not check.done():
                return False
            self._reporter_check = None
            if self._reporter_binding == expected:
                known, pool_id = check.result()
                if known and pool_id != expected[0]:
                    self._restored_until = 0
                return known and pool_id == expected[0]
        self._reporter_binding = expected
        self._reporter_check = start_reporter_check(client, self.handle)
        return False

    def record(self, **changes):
        state = {**self.state, **changes}
        private_json(self.path, state)
        if state != self.state:
            self._reporter_binding = None
            self._restored_until = 0
        self.state = state

    def remember_secret(self, response):
        issued = secret_field(response)
        if issued and issued["account_secret"] != self.secret:
            current = store.read_json(self.creds)
            if not current or current.get("server") != self.cfg["server"]:
                raise ValueError("session credentials unavailable")
            private_json(self.creds, {**current, **issued})
            self.secret = issued["account_secret"]

    def compare_pool(self, client):
        known, pool = current_pool(client, self.handle)
        if known and pool != self.state["pool"]:
            self.record(phase="moved", moved_to=pool)
        return known

    def prepare_account(self, client, account_id, *, allow_unassigned=False):
        state = self.state
        if state.get("unreadable"):
            state = self.state = binding(self.path)
            if state.get("unreadable"):
                # Transient read/lock failure: do not treat as settled terminal state.
                return "invalid", None
        phase = state.get("phase")
        if phase in ("moved", "invalid", "rejected"):
            self.allow_unassigned_admission = False
            return phase, None
        if phase == "pending":
            if not self.compare_pool(client):
                return "waiting for pool verification", None
            if self.state["phase"] == "moved":
                return "moved", None
        enabled = self.cfg.get("account_report")
        if not enabled and not (phase and (self.cfg.get("kind") in ("codex", "claude") or self.cfg.get("quota_cmd"))):
            return "disabled", None
        if not account_id:
            return "identity unavailable", None
        if not self.secret:
            return "waiting for account secret", None
        provider = self.cfg["lyra_provider"]
        key = account.compute_key(self.secret, provider, account_id)
        if phase and state["key"] != key:
            return "identity changed", None
        if not enabled:
            return "disabled", None
        if not phase:
            known, pool, pool_kind = current_pool_info(client, self.handle)
            if not known:
                return "waiting for assigned pool", None
            if pool_kind == "local":
                # Leaving a local pool is not a cloud-to-cloud move; admit cleanly to the cloud pool.
                return "local_exit", {"provider": provider, "key": key}
            if pool is None:
                if allow_unassigned or self.allow_unassigned_admission:
                    return "admitting", {"provider": provider, "key": key}
                return "waiting for assigned pool", None
            # Write the baseline before the network call, including across an ambiguous POST.
            self.record(phase="pending", pool=pool, key=key)
        elif phase == "verified" and self.check_membership:
            if allow_unassigned or self.allow_unassigned_admission:
                known, pool, pool_kind = current_pool_info(client, self.handle)
                if not known:
                    return "waiting for pool verification", None
                if pool is not None and pool_kind != "local" and pool != self.state["pool"]:
                    self.record(phase="moved", moved_to=pool)
                    self.allow_unassigned_admission = False
                    return "moved", None
            else:
                if not self.compare_pool(client):
                    return "waiting for pool verification", None
                if self.state["phase"] == "moved":
                    return "moved", None
        self.check_membership = False
        return self.state["phase"], {"provider": provider, "key": key}

    def exchange(self, client, payload, *, in_band=None, provider_connection=None, after_local_exit=False,
                 checkin_timeout=None, native_poll_state=None):
        if isinstance(payload.get("local_pool"), dict):
            answer = _client_checkin(client, payload, timeout=checkin_timeout)
            self.remember_secret(answer)
            self.view = dict(account="local", quota="disabled")
            return answer
        if self.cfg.get("auth_mode") == "api_key" or self.cfg.get("billing_mode") == "api":
            clean = {k: v for k, v in payload.items()
                     if k not in ("account", "usage", "native_sample_at", "native_sample_age_seconds")}
            # Task #264: an HMAC of the API key under this server's account secret, never the key, and only to a
            # server that groups API seats into API pools (an older one would see a pooled API seat and refuse it).
            key = api_key_value(self.cfg) if self.api_pools and self.secret else None
            if key:
                provider = self.cfg["lyra_provider"]
                clean["api_account"] = {"provider": provider, "key": api_account_key(self.secret, provider, key)}
            self.view = dict(account="disabled", quota="disabled")
            answer = _client_checkin(client, clean, timeout=checkin_timeout)
            self.remember_secret(answer)
            return answer
        if after_local_exit:
            self.allow_unassigned_admission = True
        native_in_band = self.cfg.get("kind") in ("codex", "claude")
        uses_profile = native_in_band or self.cfg.get("account_report") or self.cfg.get("quota_cmd")
        account_id = local_identity(self.cfg) if uses_profile else None
        reason, report = self.prepare_account(client, account_id, allow_unassigned=after_local_exit)
        restored = native_in_band and self.restored_reporter(client, account_id, in_band, provider_connection)
        # A preflight /me can take time. Do not bind its old identity to a new profile.
        latest_id = local_identity(self.cfg) if uses_profile else None
        if latest_id != account_id:
            self._reporter_binding = None
            self._restored_until = 0
            reason, report = "identity changed", None
        if native_in_band:
            sample = in_band
            binding_ready = restored or not self.state or reason in ("verified", "pending", "disabled", "admitting", "local_exit")
            if (not binding_ready or not latest_id or not sample or sample.account_id != latest_id
                    or not 0 <= self.cache.clock() - sample.measured < MAX_AGE
                    or _sample_period_ended(sample, self.cache.wall())):
                sample = None
            poll_state = "ready" if sample else (native_poll_state or "waiting")
        else:
            sample, poll_state = self.cache.latest(self.cfg, latest_id)
        if reason == "identity changed":
            sample, poll_state = None, "waiting"
        if not sample and (native_in_band or reason == "identity changed"):
            for key in ("usage", "native_sample_at", "native_sample_age_seconds"):
                payload.pop(key, None)
        if reason == "local_exit" and "local_pool" not in payload:
            payload["local_pool"] = None
        if report:
            payload["account"] = report
        if self.state.get("phase") in ("pending", "moved"):
            payload["verify_account_pool"] = True
        if sample:
            if native_in_band and self.state:
                # Qualify the write in case an operator moves the reporter after preflight.
                payload["expected_usage_pool_id"] = self.state["pool"]
            payload["usage"] = {"metrics": sample.metrics}
            payload["native_sample_at"] = sample.timestamp
            payload["native_sample_age_seconds"] = max(0, self.cache.clock() - sample.measured)
        answer = _client_checkin(client, payload, timeout=checkin_timeout)
        if report and answer.get("account") == "rejected":
            self.record(phase="rejected")
            self.allow_unassigned_admission = False
            reason = "rejected"
        elif report and reason in ("admitting", "local_exit"):
            known, new_pool, new_kind = current_pool_info(client, self.handle)
            if known and new_pool is not None and new_kind != "local":
                self.record(phase="verified", pool=new_pool, key=report["key"])
                self.allow_unassigned_admission = False
                reason = "verified"
            else:
                reason = "waiting for pool verification"
        elif report and self.state.get("phase") == "pending":
            if self.compare_pool(client):
                if self.state["phase"] == "pending":
                    self.record(phase="verified")
                self.allow_unassigned_admission = False
                reason = self.state["phase"]
            else:
                reason = "waiting for pool verification"
        elif report and self.state.get("phase") == "verified" and self.allow_unassigned_admission:
            if self.compare_pool(client):
                self.allow_unassigned_admission = False
                reason = self.state["phase"]
            else:
                reason = "waiting for pool verification"
        self.remember_secret(answer)
        accepted = bool(sample and answer.get("accepted_usage") is True)
        pool_id = answer.get("usage_pool_id") if accepted else None
        view = dict(account=reason, quota=poll_state)
        if self.state.get("phase") == "verified" and report and reason == "verified":
            view["verified_key_prefix"] = self.state["key"][:8]
        if sample:
            view.update(sample_at=sample.timestamp, accepted_usage=accepted)
            if type(pool_id) is int:
                view["usage_pool_id"] = pool_id
        if self.state.get("phase") == "moved":
            old = self.state["pool"]
            recovery = answer.get("quota_recovery") or {}
            view.update(old_pool=old, moved_to=self.state["moved_to"],
                        coverage_gap=not (recovery.get("pool_id") == old and recovery.get("covered") is True))
            now = self.cache.wall()
            if restored and accepted and pool_id == old:
                self._restored_until = now + MAX_AGE - (self.cache.clock() - sample.measured)
            elif restored or (recovery.get("pool_id") == old and recovery.get("covered") is False):
                self._restored_until = 0
            if now < self._restored_until:
                view.update(restored_reporter=True, coverage_gap=False,
                            coverage_expires_at=self._restored_until)
            elif not view["coverage_gap"]:
                view["coverage_expires_at"] = now + recovery.get("fresh_seconds_left", 0)
        self.view = view
        return answer


def diagnostic(view, now=None):
    if not view:
        return "awaiting native check-in"
    now = time.time() if now is None else now
    reason = view["account"]
    parts = ["account " + reason]
    if reason == "verified":
        parts.append("key prefix " + view["verified_key_prefix"])
    elif reason == "identity unavailable":
        parts.append("no readable account email in profile files (it may be in the OS keyring)")
    elif reason == "moved":
        if view.get("restored_reporter") and now < view.get("coverage_expires_at", 0):
            parts.append(f"reporter restored to pool {view['old_pool']}, account reports suspended")
        else:
            parts.append(f"handle moved from pool {view['old_pool']} to {view['moved_to']}, owner must restore or merge pools")
        if view.get("coverage_gap") or now >= view.get("coverage_expires_at", 0):
            parts.append("old pool lacks a confirmed fresh reporter sample, restore sidecar pending confirmation")
        else:
            parts.append("old pool has a fresh accepted reporter sample")
    parts.append("quota " + view["quota"])
    if "sample_at" in view:
        age = int(now - view["sample_at"])
        fresh = 0 <= age < MAX_AGE
        parts.append(f"sample age {age}s ({'fresh' if fresh else 'expired'})")
        if view.get("accepted_usage"):
            parts.append(f"accepted for pool {view['usage_pool_id']}" if "usage_pool_id" in view else "accepted, pool unconfirmed")
        else:
            parts.append("not accepted as reporter")
    return ", ".join(parts)
