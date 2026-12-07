"""Tests for legatus grok-quota, Grok credits parsing, auth hardening, and reset expiry cache drop."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import http.server
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from legatuslib import config, grok_quota, quota  # noqa: E402


SCRIPTS_DIR = Path(__file__).resolve().parent
GROK_QUOTA_CLI = SCRIPTS_DIR / "grok_quota.py"
LEGATUS_CLI = SCRIPTS_DIR / "legatus.py"

ACCESS_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJzZW50aW5lbCJ9.ACCESS_SIG_SENTINEL_999"
OLDER_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJvbGRlciJ9.OLDER_SIG_SENTINEL_111"
EXPIRED_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJleHBpcmVkIn0.EXPIRED_SIG_SENTINEL_222"
OTHER_ISSUER_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJvdGhlciJ9.OTHER_SIG_SENTINEL_333"
REFRESH_SENTINEL = "REFRESH_TOKEN_SENTINEL_888"
EMAIL_SENTINEL = "sentinel-user@example.test"
USER_ID_SENTINEL = "USER_ID_SENTINEL_777"
TEAM_ID_SENTINEL = "TEAM_ID_SENTINEL_666"
RAW_BODY_SENTINEL = "RAW_RESPONSE_SENTINEL_555"

ELON_SAMPLE = {
    "config": {
        "creditUsagePercent": 5.0,
        "isUnifiedBillingUser": True,
        "currentPeriod": {
            "type": "USAGE_PERIOD_TYPE_WEEKLY",
            "start": "2026-12-05T07:01:32.770053+00:00",
            "end": "2026-12-12T07:01:32.770053+00:00",
        },
        "billingPeriodStart": "2026-12-05T07:01:32.770053+00:00",
        "billingPeriodEnd": "2026-12-12T07:01:32.770053+00:00",
        "productUsage": [
            {"product": "GrokBuild", "usagePercent": 5.0},
        ],
        "onDemandCap": {"val": 0},
        "onDemandUsed": {"val": 0},
        "prepaidBalance": {"val": 7000},
        "topUpMethod": "TOP_UP_METHOD_SAVED_PAYMENT_METHOD",
    }
}

NON_CREDITS_PAYLOAD = {
    "monthlyLimit": {"val": 1000},
    "used": {"val": 0},
}


def _iso_offset(delta_seconds):
    dt = datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)
    return dt.isoformat()


def _write_auth(home_dir, doc, mode=0o600):
    home_dir.mkdir(parents=True, exist_ok=True)
    path = home_dir / "auth.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _make_auth_entry(token, expires_at):
    return {
        "key": token,
        "expires_at": expires_at,
        "refresh_token": REFRESH_SENTINEL,
        "email": EMAIL_SENTINEL,
        "user_id": USER_ID_SENTINEL,
        "team_id": TEAM_ID_SENTINEL,
    }


class _HTTPMixin:
    def _start_server(self, handler_cls):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def stop():
            srv.shutdown()
            thread.join(2)
            srv.server_close()

        self.addCleanup(stop)
        return srv.server_address[1]


class GrokQuotaParserTests(unittest.TestCase):
    def test_elon_sample_maps_exact_metric_and_group(self):
        # Pinned clock before 2026-12-12 so Elon's live fixture stays valid across time.
        sample_now = datetime(2026, 12, 6, 15, 0, 0, tzinfo=timezone.utc).timestamp()
        metrics = grok_quota.parse_grok_credits(ELON_SAMPLE, now=sample_now)
        expected = [{
            "name": "Weekly window",
            "remaining_pct": 95.0,
            "used_pct": 5.0,
            "resets_at": "2026-12-12T07:01:32.770053+00:00",
            "group": "GrokBuild",
        }]
        self.assertEqual(metrics, expected)
        # quota.parse_metrics has no Grok config branch; it accepts the row JSON printed by grok-quota.
        self.assertEqual(quota.parse_metrics(json.dumps({"metrics": metrics})), expected)
        with self.assertRaises((ValueError, KeyError)):
            quota.parse_metrics(json.dumps(ELON_SAMPLE))
        serialized = json.dumps(metrics)
        for forbidden in ("onDemand", "prepaidBalance", "topUpMethod", "SAVED_PAYMENT_METHOD"):
            self.assertNotIn(forbidden, serialized)

    def test_period_types_rounding_group_clip_and_timestamps(self):
        future_plus = "2099-01-10T12:34:56.789012+00:00"
        future_z6 = "2099-01-10T12:34:56.789012Z"
        future_z9 = "2099-01-10T12:34:56.789012345Z"
        future_tz = "2099-01-10T20:34:56.789012+08:00"
        self.assertEqual(grok_quota.parse_iso_timestamp(future_z6), grok_quota.parse_iso_timestamp(future_plus))
        self.assertEqual(grok_quota.parse_iso_timestamp(future_z9), grok_quota.parse_iso_timestamp(future_plus))
        self.assertEqual(grok_quota.parse_iso_timestamp(future_tz), grok_quota.parse_iso_timestamp(future_z6))
        with self.assertRaises(ValueError):
            grok_quota.parse_iso_timestamp("2099-01-10T12:34:56.789012")

        for raw_type, expected_name in (
            ("USAGE_PERIOD_TYPE_WEEKLY", "Weekly window"),
            ("USAGE_PERIOD_TYPE_MONTHLY", "Monthly window"),
            ("USAGE_PERIOD_TYPE_DAILY", "Daily window"),
            ("USAGE_PERIOD_TYPE_FIVE_HOUR", "5-hour window"),
        ):
            payload = copy.deepcopy(ELON_SAMPLE)
            payload["config"]["creditUsagePercent"] = 12.34
            payload["config"]["currentPeriod"]["type"] = raw_type
            payload["config"]["currentPeriod"]["end"] = future_z9 if raw_type.endswith("DAILY") else future_plus
            payload["config"]["productUsage"] = [{"product": "G" * 40}]
            with self.subTest(raw_type=raw_type):
                metrics = grok_quota.parse_grok_credits(payload)
                self.assertEqual(len(metrics), 1)
                self.assertEqual(metrics[0]["name"], expected_name)
                self.assertEqual(metrics[0]["used_pct"], 12.3)
                self.assertEqual(metrics[0]["remaining_pct"], 87.7)
                self.assertEqual(metrics[0]["group"], "G" * 32)
                self.assertEqual(metrics[0]["resets_at"], payload["config"]["currentPeriod"]["end"])
                self.assertEqual(quota.parse_metrics(json.dumps({"metrics": metrics})), metrics)

        no_group = copy.deepcopy(ELON_SAMPLE)
        no_group["config"]["currentPeriod"]["end"] = future_z6
        no_group["config"]["productUsage"] = [{"product": 123}]
        metrics = grok_quota.parse_grok_credits(no_group)
        self.assertNotIn("group", metrics[0])

    def test_refuses_invalid_payloads_flags_ended_period_unknown_type_and_non_credits(self):
        future = "2099-01-10T12:00:00+00:00"
        past = "2020-01-01T00:00:00Z"

        cases = []

        not_unified = copy.deepcopy(ELON_SAMPLE)
        not_unified["config"]["isUnifiedBillingUser"] = False
        not_unified["config"]["currentPeriod"]["end"] = future
        cases.append(("unified_false", not_unified))

        truthy_int = copy.deepcopy(ELON_SAMPLE)
        truthy_int["config"]["isUnifiedBillingUser"] = 1
        truthy_int["config"]["currentPeriod"]["end"] = future
        cases.append(("unified_non_bool", truthy_int))

        ended = copy.deepcopy(ELON_SAMPLE)
        ended["config"]["currentPeriod"]["end"] = past
        cases.append(("ended_period", ended))

        naive = copy.deepcopy(ELON_SAMPLE)
        naive["config"]["currentPeriod"]["end"] = "2099-01-10T12:00:00.123456"
        cases.append(("naive_period_end", naive))

        unknown_type = copy.deepcopy(ELON_SAMPLE)
        unknown_type["config"]["currentPeriod"]["type"] = "USAGE_PERIOD_TYPE_YEARLY"
        unknown_type["config"]["currentPeriod"]["end"] = future
        cases.append(("unknown_period_type", unknown_type))

        for bad_pct_label, bad_pct in (("negative", -0.1), ("over_100", 100.1), ("bool", True), ("nan", float("nan")), ("inf", float("inf"))):
            bad = copy.deepcopy(ELON_SAMPLE)
            bad["config"]["creditUsagePercent"] = bad_pct
            bad["config"]["currentPeriod"]["end"] = future
            cases.append((f"pct_{bad_pct_label}", bad))

        cases.append(("non_credits_payload", NON_CREDITS_PAYLOAD))
        cases.append(("missing_config", {}))

        for label, payload in cases:
            with self.subTest(label=label), self.assertRaises(ValueError):
                grok_quota.parse_grok_credits(payload)


class GrokQuotaAuthAndHomeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_selects_latest_valid_xai_jwt_and_ignores_other_or_expired_entries(self):
        home = self.root / "grok_home"
        _write_auth(home, {
            "https://other.issuer.example::cli": _make_auth_entry(OTHER_ISSUER_JWT, "2099-01-10T12:34:56.789012345Z"),
            "https://auth.x.ai::nonjwt": _make_auth_entry("not.a.jwt.with.too.many.parts", _iso_offset(7200)),
            "https://auth.x.ai::badchars": _make_auth_entry("aaa.bbb.bad$sig", _iso_offset(7200)),
            "https://auth.x.ai::naive": _make_auth_entry("aaa.bbb.ccc", "2099-01-10T12:34:56.789012"),
            "https://auth.x.ai::expired": _make_auth_entry(EXPIRED_JWT, _iso_offset(-60)),
            "https://auth.x.ai::older": _make_auth_entry(OLDER_JWT, _iso_offset(600)),
            "https://auth.x.ai::latest9z": _make_auth_entry(ACCESS_JWT, "2099-01-10T12:34:56.789012345Z"),
        })
        self.assertEqual(grok_quota.read_access_token(home), ACCESS_JWT)

    def test_refuses_all_expired_symlink_or_world_readable_auth_file(self):
        expired_home = self.root / "expired_home"
        _write_auth(expired_home, {
            "https://auth.x.ai::old": _make_auth_entry(EXPIRED_JWT, _iso_offset(-10)),
        })
        with self.assertRaises(ValueError) as ctx:
            grok_quota.read_access_token(expired_home)
        self.assertNotIn(EXPIRED_JWT, str(ctx.exception))
        self.assertNotIn(REFRESH_SENTINEL, str(ctx.exception))

        target = _write_auth(self.root / "target", {
            "https://auth.x.ai::ok": _make_auth_entry(ACCESS_JWT, _iso_offset(3600)),
        })
        sym_home = self.root / "sym_home"
        sym_home.mkdir()
        (sym_home / "auth.json").symlink_to(target)
        with self.assertRaises(ValueError) as sym_ctx:
            grok_quota.read_access_token(sym_home)
        self.assertNotIn(ACCESS_JWT, str(sym_ctx.exception))

        if os.name != "nt":
            open_home = self.root / "open_home"
            _write_auth(open_home, {
                "https://auth.x.ai::ok": _make_auth_entry(ACCESS_JWT, _iso_offset(3600)),
            }, mode=0o644)
            with self.assertRaises(ValueError) as mode_ctx:
                grok_quota.read_access_token(open_home)
            self.assertNotIn(ACCESS_JWT, str(mode_ctx.exception))

    def test_resolve_grok_home_precedence_with_fake_homes(self):
        fake_user = self.root / "fake_user"
        custom_env = self.root / "env_grok"
        explicit_arg = self.root / "arg_grok"
        self.assertEqual(
            grok_quota.resolve_grok_home(env={"HOME": str(fake_user), "GROK_HOME": str(custom_env)}, grok_home=str(explicit_arg)),
            explicit_arg,
        )
        self.assertEqual(
            grok_quota.resolve_grok_home(env={"HOME": str(fake_user), "GROK_HOME": str(custom_env)}),
            custom_env,
        )
        self.assertEqual(
            grok_quota.resolve_grok_home(env={"HOME": str(fake_user)}),
            fake_user / ".grok",
        )


class GrokQuotaNetworkAndLeakTests(_HTTPMixin, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "grok_home"
        _write_auth(self.home, {
            "https://auth.x.ai::cli": _make_auth_entry(ACCESS_JWT, _iso_offset(3600)),
        })

    def test_fetch_loopback_redirect_refusal_oversize_and_no_sentinel_leaks(self):
        seen_requests = []
        sentinels = (ACCESS_JWT, REFRESH_SENTINEL, EMAIL_SENTINEL, USER_ID_SENTINEL, TEAM_ID_SENTINEL, RAW_BODY_SENTINEL)

        fixed_end = _iso_offset(86400)

        class Handler(http.server.BaseHTTPRequestHandler):
            mode = "ok"

            def log_message(self, *a):
                pass

            def do_GET(self):
                seen_requests.append((self.path, self.headers.get("Authorization"), self.headers.get("Accept"), self.headers.get("User-Agent")))
                if self.path == "/redirect-target":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if Handler.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/redirect-target")
                    self.end_headers()
                    return
                if Handler.mode == "http_error":
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write((RAW_BODY_SENTINEL + " server error").encode("utf-8"))
                    return
                if Handler.mode == "bad_json":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write((RAW_BODY_SENTINEL + " not-json").encode("utf-8"))
                    return
                if Handler.mode == "oversize":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b" " * (grok_quota.MAX_RESPONSE_BYTES + 100))
                    return
                if Handler.mode == "non_credits":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({**NON_CREDITS_PAYLOAD, "secret": RAW_BODY_SENTINEL}).encode("utf-8"))
                    return
                payload = copy.deepcopy(ELON_SAMPLE)
                payload["config"]["currentPeriod"]["end"] = fixed_end
                payload["debug_secret"] = RAW_BODY_SENTINEL
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))

        port = self._start_server(Handler)
        url = f"http://127.0.0.1:{port}/v1/billing?format=credits"
        metrics = grok_quota.fetch_usage(env={"GROK_HOME": str(self.home)}, endpoint_url=url)
        self.assertEqual(len(metrics), 1)
        self.assertEqual(metrics[0]["name"], "Weekly window")
        self.assertEqual(metrics[0]["used_pct"], 5.0)
        self.assertEqual(metrics[0]["remaining_pct"], 95.0)
        self.assertEqual(metrics[0]["group"], "GrokBuild")
        self.assertEqual(seen_requests[-1], (
            "/v1/billing?format=credits",
            f"Bearer {ACCESS_JWT}",
            "application/json",
            "legatus-grok-quota/1",
        ))
        for s in sentinels:
            self.assertNotIn(s, json.dumps(metrics))

        # `legatus.main(["grok-quota", ...])` emits sanitized metrics JSON cleanly under broken HOME.
        out_buf, err_buf = io.StringIO(), io.StringIO()
        import legatus
        with patch.object(grok_quota, "BILLING_URL", url), \
             patch.dict(os.environ, {"HOME": "/nonexistent-home-for-test"}), \
             patch.object(sys, "stdout", out_buf), patch.object(sys, "stderr", err_buf):
            rc = legatus.main(["grok-quota", "--grok-home", str(self.home)])
        self.assertEqual(rc, 0, err_buf.getvalue())
        self.assertEqual(err_buf.getvalue(), "")
        cli_metrics = quota.parse_metrics(out_buf.getvalue())
        self.assertEqual(cli_metrics, metrics)
        for s in sentinels:
            self.assertNotIn(s, out_buf.getvalue() + err_buf.getvalue())

        # Redirect refused without following or forwarding Authorization.
        seen_requests.clear()
        Handler.mode = "redirect"
        with self.assertRaises(ValueError) as redir_exc:
            grok_quota.fetch_usage(env={"GROK_HOME": str(self.home)}, endpoint_url=url)
        self.assertEqual(len(seen_requests), 1)
        for s in sentinels:
            self.assertNotIn(s, str(redir_exc.exception))

        # Non-HTTPS non-loopback, wrong host, or missing format=credits are refused.
        for bad_url in (
            "http://cli-chat-proxy.grok.com/v1/billing?format=credits",
            "https://evil.example/v1/billing?format=credits",
            f"http://127.0.0.1:{port}/v1/billing",
            f"http://127.0.0.1:{port}/v1/billing?format=other",
            "https://cli-chat-proxy.grok.com/v1/other?format=credits",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                grok_quota.validate_endpoint_url(bad_url)

        # HTTP error / bad JSON / oversize / non-credits payload never leak sentinels.
        for mode in ("http_error", "bad_json", "oversize", "non_credits"):
            Handler.mode = mode
            with self.subTest(mode=mode), self.assertRaises(ValueError) as exc:
                grok_quota.fetch_usage(env={"GROK_HOME": str(self.home)}, endpoint_url=url)
            for s in sentinels:
                self.assertNotIn(s, str(exc.exception))

        # CLI `legatus.py grok-quota` & `grok_quota.py` with broken HOME and captured logs/output.
        log_buf = io.StringIO()
        handler = logging.StreamHandler(log_buf)
        logger = logging.getLogger("legatuslib.quota")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        # Missing/open permissions failure path via CLI never leaks sentinels.
        os.chmod(self.home / "auth.json", 0o644) if os.name != "nt" else None
        for cmd in (
            [sys.executable, str(LEGATUS_CLI), "grok-quota", "--grok-home", str(self.home)],
            [sys.executable, str(GROK_QUOTA_CLI), "--grok-home", str(self.home)],
        ):
            proc = subprocess.run(
                cmd,
                env={**os.environ, "HOME": "/nonexistent-home-for-test"},
                capture_output=True, text=True, check=False, timeout=10,
            )
            if os.name != "nt":
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
            combined = proc.stdout + proc.stderr + log_buf.getvalue()
            for s in sentinels:
                self.assertNotIn(s, combined)


class GrokQuotaConfigAndCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_grok_config_inert_until_quota_cmd_configured_and_quota_cache_drops_expired_resets_at(self):
        grok_home = self.root / "grok_home"
        grok_home.mkdir()
        doc = {
            "server": "http://127.0.0.1:9999",
            "workspaces": [str(self.root)],
            "providers": {
                "grok": {
                    "command": ["grok", "agent", "stdio"],
                    "quota_cmd": [sys.executable, str(LEGATUS_CLI), "grok-quota"],
                },
                "grok-inert": {
                    "kind": "acp",
                    "lyra_provider": "xai",
                    "command": ["grok", "agent", "stdio"],
                },
            },
            "sessions": [
                {"handle": "grok-alpha", "provider": "grok", "workspace": str(self.root), "profile_dir": str(grok_home)},
                {"handle": "grok-beta", "provider": "grok-inert", "workspace": str(self.root), "env": {"GROK_HOME": str(grok_home)}},
            ],
        }
        validated = config.validate(doc)
        self.assertEqual(validated["grok-alpha"]["lyra_provider"], "xai")
        self.assertEqual(validated["grok-alpha"]["profile_env"], "GROK_HOME")
        self.assertIsNone(validated["grok-beta"]["quota_cmd"])
        argv, env = quota.command(validated["grok-alpha"])
        self.assertEqual(argv, [sys.executable, str(LEGATUS_CLI), "grok-quota"])
        self.assertEqual(env["GROK_HOME"], str(grok_home.resolve()))

        # Period expiry cache test: even within MAX_AGE (600s), ended resets_at drops sample.
        mono_now = 1000.0
        wall_now = datetime(2026, 12, 12, 7, 0, 0, tzinfo=timezone.utc).timestamp()
        reset_at = "2026-12-12T07:01:32.770053+00:00"
        runner = Mock(return_value=[{
            "name": "Weekly window",
            "remaining_pct": 95.0,
            "used_pct": 5.0,
            "resets_at": reset_at,
            "group": "GrokBuild",
        }])
        cache = quota.QuotaCache(runner=runner, clock=lambda: mono_now, wall=lambda: wall_now)
        self.addCleanup(cache.close)

        cfg = validated["grok-alpha"]
        self.assertIsNone(cache.latest(cfg, None)[0])
        with cache.lock:
            workers = [e.worker for e in cache.entries.values() if e.worker]
        for w in workers:
            w.join(4)

        sample_before_end, state_before = cache.latest(cfg, None)
        self.assertIsNotNone(sample_before_end)
        self.assertEqual(state_before, "ready")

        # Advance monotonic by 60s (< MAX_AGE 600s) and wall past resets_at: cached sample MUST be dropped!
        mono_now = 1060.0
        wall_now = datetime(2026, 12, 12, 7, 1, 33, tzinfo=timezone.utc).timestamp()
        sample_after_end, _state_after = cache.latest(cfg, None)
        self.assertIsNone(sample_after_end)

        # Multi-metric + Unix-epoch resets_at also drop as soon as any metric's resets_at is in the past.
        epoch_cache = quota.QuotaCache(
            runner=lambda _cfg: [
                {"name": "Future", "remaining_pct": 80.0, "resets_at": "2099-01-01T00:00:00Z"},
                {"name": "Epoch", "remaining_pct": 50.0, "resets_at": "1800000000"},
            ],
            clock=lambda: mono_now,
            wall=lambda: wall_now,
        )
        self.addCleanup(epoch_cache.close)
        wall_now = 1799999990.0
        self.assertIsNone(epoch_cache.latest(cfg, None)[0])
        with epoch_cache.lock:
            workers = [e.worker for e in epoch_cache.entries.values() if e.worker]
        for w in workers:
            w.join(4)
        self.assertIsNotNone(epoch_cache.latest(cfg, None)[0])
        wall_now = 1800000000.0
        self.assertIsNone(epoch_cache.latest(cfg, None)[0])


if __name__ == "__main__":
    unittest.main()
