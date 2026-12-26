"""Task #494 tests: provider account/CAPTCHA verification detection, redaction, and Owner alerts."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from legatuslib import claude, codex, events, guardrails, jsonrpc, openai_local, verification, watchdog
from legatuslib.acp import AcpSession
from legatuslib.connector import LyraError, store
from legatuslib.session import Session


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += float(seconds)
        return self.t


class VerificationDetectorTests(unittest.TestCase):
    def test_provider_error_positive_cases(self):
        cases = [
            (
                "Verification Required\n\nTo continue using this service, please verify your account:\n"
                "https://accounts.google.com/signin/v2/challenge/selection?flowName=test",
                "account_verification",
            ),
            (
                "Account verification required. Visit https://auth.example.test/verify?token=abc to continue.",
                "account_verification",
            ),
            (
                "Please verify it's you before continuing in your browser.",
                "account_verification",
            ),
            (
                "We detected unusual traffic from your account. Please verify your identity at "
                "https://auth.example.test/security-check",
                "account_verification",
            ),
            (
                "Your access has been temporarily restricted. Confirm your identity in your browser.",
                "account_verification",
            ),
            (
                "\x1b[31mError:\x1b[0m Additional verification is required to continue.",
                "account_verification",
            ),
            (
                "HTTP 403: Please complete the CAPTCHA challenge to continue.",
                "captcha",
            ),
            (
                "<html><title>Just a moment...</title><body>Checking your browser before accessing "
                "the site. https://challenges.cloudflare.com/turnstile/v0/api.js</body></html>",
                "captcha",
            ),
            (
                "Blocked by Cloudflare Turnstile (cf-chl) anti-bot challenge.",
                "captcha",
            ),
            (
                "Human verification required. Please verify that you are human.",
                "captcha",
            ),
            (
                "reCAPTCHA verification failed; solve the captcha to continue.",
                "captcha",
            ),
            (
                "Visit https://www.google.com/sorry/index?continue=https://example.test to continue.",
                "captcha",
            ),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected, sample=text[:60]):
                self.assertEqual(verification.detect_provider_error_verification(text), expected)

    def test_provider_error_negative_cases_preserve_existing_error_kinds(self):
        non_gates = [
            "",
            "401 Unauthorized: Invalid API key provided.",
            "authentication_failed: please run login again",
            "Session expired. Sign in to continue.",
            "Rate limit exceeded (HTTP 429)",
            "maximum context length exceeded: 128000 tokens",
            "SSL: CERTIFICATE_VERIFY_FAILED: unable to verify the first certificate",
            "Host key verification failed.",
            "GPG signature verification failed for commit abcdef12",
            "Checksum verification required before unpacking archive",
            "verify_pin.py failed with 1 audit finding",
            "Schema verification failed on table messages",
            "Webhook signature verification failed (invalid HMAC)",
            "Email format verification failed",
            "Build verification complete: 42 tests passed",
            "Connection reset by peer",
        ]
        for text in non_gates:
            with self.subTest(sample=text[:60]):
                self.assertIsNone(verification.detect_provider_error_verification(text))

    def test_extract_error_text_bounded_and_nested(self):
        nested = {
            "message": "Upstream error",
            "data": {"nested": ["Verification Required", {"url": "https://auth.example.test/verify?x=1"}]},
        }
        out = verification.extract_error_text(nested)
        self.assertIn("Verification Required", out)
        self.assertIn("https://auth.example.test/verify?x=1", out)
        self.assertEqual(verification.detect_provider_error_verification(out), "account_verification")

        huge = {"a": "x" * 20000}
        self.assertLessEqual(len(verification.extract_error_text(huge, limit=256)), 256)

    def test_plain_text_gate_positive_cases(self):
        gates = [
            (
                "Verification Required\n\n"
                "To continue using this service, please verify your account:\n"
                "https://accounts.google.com/signin/v2/challenge/pwd?cid=1",
                "account_verification",
            ),
            (
                "Account verification required. Open https://auth.example.test/verify?id=42 in your browser to continue.",
                "account_verification",
            ),
            (
                "Verify it's you\nPlease complete verification at https://auth.example.test/challenge/9",
                "account_verification",
            ),
            (
                "Just a moment...\nChecking your browser before accessing the service. "
                "Please verify you are human to continue.",
                "captcha",
            ),
            (
                "We detected unusual traffic from your account.\n"
                "Please complete the CAPTCHA in your browser to continue.",
                "captcha",
            ),
        ]
        for text, expected in gates:
            with self.subTest(expected=expected, sample=text[:60]):
                self.assertEqual(
                    verification.detect_plain_text_verification_gate(
                        text, had_tools=False, incoming_texts=["Summarize the last diff."],
                    ),
                    expected,
                )

    def test_plain_text_gate_strict_false_positive_immunity(self):
        exact_gate = (
            "Verification Required\n\n"
            "To continue using this service, please verify your account:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd"
        )
        # 1. Any turn that ran a tool is immune, even if it prints a verbatim fixture.
        self.assertIsNone(
            verification.detect_plain_text_verification_gate(
                exact_gate, had_tools=True, incoming_texts=["Print fixture.txt"],
            )
        )
        # 2. Conversations already discussing verification/CAPTCHA gates are immune on normal end_turn.
        self.assertIsNone(
            verification.detect_plain_text_verification_gate(
                exact_gate,
                had_tools=False,
                incoming_texts=["How should we handle a Verification Required or CAPTCHA prompt?"],
            )
        )
        # 3. Echoing a URL supplied in the incoming chat is immune.
        self.assertIsNone(
            verification.detect_plain_text_verification_gate(
                "Verification Required\nPlease verify your account: https://auth.example.test/verify?id=99",
                had_tools=False,
                incoming_texts=["Check why https://auth.example.test/verify?id=99 broke."],
            )
        )

        # 4. Ordinary prose, reviews, quotes, code, markdown, mentions, questions, and long text.
        benign_replies = [
            # Inline backticks / code blocks
            "Classify `Verification Required` and `CAPTCHA` prompts cleanly.",
            "```text\nVerification Required\nPlease verify your account at https://auth.example.test/verify\n```",
            # Quoted verification strings in prose
            'The provider emitted "Verification Required: verify your account at https://auth.example.test/verify" earlier.',
            "It returned 'Human verification required: complete the CAPTCHA to continue' on stderr.",
            # Markdown heading / checklist / table / diff
            "## Verification Required\nPlease verify your account at https://auth.example.test/verify",
            "- **Verification Required:** handled via https://auth.example.test/verify",
            "| Signal | Action |\n| --- | --- |\n| CAPTCHA required | Alert Owner |",
            "diff --git a/foo.py b/foo.py\n@@ -1,2 +1,2 @@\n+Verification Required",
            # Lyra teammate mention / task ref
            "@larry Verification Required prompt handling is ready for review in #494.",
            # Engineering/test meta-vocabulary
            "def test_gate(): assert error_kind == 'verification_required'",
            "This detector heuristic avoids false positives on CAPTCHA strings in unit tests.",
            # Conversational lead-ins
            "Sure, account verification required prompts are sent to Owner: https://auth.example.test/verify",
            "LGTM, human verification required looks solid.",
            "Note: Please verify your account at https://auth.example.test/verify when prompted.",
            # Conversational question (outside URL)
            "Verification required on the account? Visit https://auth.example.test/verify to check.",
            # Buried past the first two lines
            "Everything builds cleanly.\nAll tests pass.\nAlso note:\n"
            "Verification Required: verify your account at https://auth.example.test/verify",
            # Too long (> 900 chars)
            exact_gate + "\n" + ("Additional analysis paragraph. " * 40),
            # Bare phrase without concrete challenge/action cue
            "Verification required.",
        ]
        for reply in benign_replies:
            with self.subTest(sample=reply[:70]):
                self.assertIsNone(
                    verification.detect_plain_text_verification_gate(
                        reply, had_tools=False, incoming_texts=["Normal status question."],
                    )
                )


class AdapterVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_jsonrpc_dispatch_marks_verification_rpc_error(self):
        loop = asyncio.get_running_loop()
        conn = object.__new__(jsonrpc.Connection)
        conn.observer = None
        conn.envelope = "strict"
        conn.inbound_seq = 0
        conn.last_response_seq = 0
        conn._pending = {}

        fut1 = loop.create_future()
        conn._pending[1] = fut1
        await conn._dispatch({
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32602,
                "message": "Verification Required: please verify your account at https://accounts.google.com/signin/v2/challenge/pwd",
            },
        })
        with self.assertRaises(jsonrpc.RpcError) as ctx1:
            fut1.result()
        self.assertTrue(ctx1.exception.verification_required)
        self.assertEqual(ctx1.exception.kind, verification.VERIFICATION_ERROR_KIND)
        self.assertEqual(ctx1.exception.verification_category, "account_verification")
        self.assertFalse(ctx1.exception.thread_fault)

        # Ordinary RPC error must keep no .kind attribute so existing defaults stay untouched.
        fut2 = loop.create_future()
        conn._pending[2] = fut2
        await conn._dispatch({
            "jsonrpc": "2.0",
            "id": 2,
            "error": {"code": -32603, "message": "Internal failure"},
        })
        with self.assertRaises(jsonrpc.RpcError) as ctx2:
            fut2.result()
        self.assertFalse(ctx2.exception.verification_required)
        self.assertFalse(hasattr(ctx2.exception, "kind"))
        self.assertEqual(getattr(ctx2.exception, "kind", "rpc_error"), "rpc_error")

    async def test_jsonrpc_and_acp_stderr_exit_upgrades_to_verification_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_acp.py"
            script.write_text(
                "import json, sys\n"
                "for line in sys.stdin:\n"
                "    msg = json.loads(line)\n"
                "    m = msg.get('method')\n"
                "    if m == 'initialize':\n"
                "        out = {'jsonrpc': '2.0', 'id': msg['id'], 'result': {'protocolVersion': 1, 'agentCapabilities': {}}}\n"
                "        sys.stdout.write(json.dumps(out) + '\\n'); sys.stdout.flush()\n"
                "    elif m == 'session/new':\n"
                "        out = {'jsonrpc': '2.0', 'id': msg['id'], 'result': {'sessionId': 's-1'}}\n"
                "        sys.stdout.write(json.dumps(out) + '\\n'); sys.stdout.flush()\n"
                "    elif m == 'session/prompt':\n"
                "        sys.stderr.write('Cloudflare Turnstile CAPTCHA challenge required (cf-chl)\\n')\n"
                "        sys.stderr.flush()\n"
                "        sys.exit(1)\n",
                encoding="utf-8",
            )
            seen = []
            acp = AcpSession(tmp, seen.append)
            await acp.open([sys.executable, str(script)], log_path=Path(tmp) / "acp.log")
            try:
                with self.assertRaises(jsonrpc.TransportError) as ctx:
                    await acp.prompt("Hello")
                self.assertEqual(ctx.exception.kind, verification.VERIFICATION_ERROR_KIND)
                self.assertEqual(ctx.exception.verification_category, "captcha")
                err_events = [e for e in seen if e.get("kind") == "error"]
                self.assertEqual(len(err_events), 1)
                self.assertEqual(err_events[0]["error_kind"], verification.VERIFICATION_ERROR_KIND)
                self.assertEqual(err_events[0]["verification_category"], "captcha")
                self.assertEqual(err_events[0]["verification_source"], "provider_stderr")
            finally:
                await acp.close()

    async def test_acp_startup_stderr_verification_gate_raises_verification_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_acp_startup.py"
            script.write_text(
                "import sys\n"
                "sys.stderr.write('Account verification required. Visit https://accounts.example.test/verify to continue.\\n')\n"
                "sys.stderr.flush()\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            acp = AcpSession(tmp, lambda _ev: None)
            try:
                with self.assertRaises(jsonrpc.TransportError) as ctx:
                    await acp.open([sys.executable, str(script)], log_path=Path(tmp) / "acp.log")
                self.assertEqual(ctx.exception.kind, verification.VERIFICATION_ERROR_KIND)
                self.assertEqual(ctx.exception.verification_category, "account_verification")
            finally:
                await acp.close()

    async def test_claude_error_kind_and_stderr_exit(self):
        self.assertEqual(
            claude.error_kind({
                "api_error_status": 403,
                "result": "Please verify you are human (Cloudflare Turnstile challenge)",
            }),
            verification.VERIFICATION_ERROR_KIND,
        )
        self.assertEqual(
            claude.error_kind({"api_error_status": 403, "error": "authentication_failed", "result": "Not logged in"}),
            "auth_required",
        )
        self.assertEqual(
            claude.error_kind({"result": "SSL: CERTIFICATE_VERIFY_FAILED"}),
            "model_error",
        )

        # Subprocess ClaudeConnection exiting after writing verification prompt to stderr.
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_claude_exit.py"
            script.write_text(
                "import sys\n"
                "sys.stderr.write('Human verification required: solve the CAPTCHA to continue.\\n')\n"
                "sys.stderr.flush()\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            closed = []
            conn = await claude.ClaudeConnection.open(
                [sys.executable, str(script)],
                tmp,
                lambda _c, _m: None,
                lambda _c, _s, _r: {},
                lambda _c, reason: closed.append(reason),
                env=dict(os.environ),
            )
            await conn.disconnected
            self.assertEqual(conn._error, verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(conn._verification_category, "captcha")
            self.assertEqual(closed, [verification.VERIFICATION_ERROR_KIND])

    async def test_claude_prompt_error_result_emits_verification_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            sess = claude.ClaudeSession(tmp, seen.append, policy="read_only")
            sess.session_id = "cl-1"

            class _FakeConn:
                closed = False
                connection_identity = None
                def cancel_pending_subtype(self, _subtype):
                    pass
                def clear_recent_stderr(self):
                    pass
                def recent_stderr_text(self):
                    return ""
                async def control_request(self, _req, _timeout):
                    return {}
                async def write(self, _frame, **_kw):
                    sess.terminal.set_result({
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "api_error_status": 403,
                        "result": "Verification Required: please verify your account at https://auth.example.test/verify",
                    })
                disconnected = asyncio.get_running_loop().create_future()

            sess.connection = _FakeConn()
            res = await sess.prompt("Hello")
            self.assertEqual(res, {"stopReason": "failed"})
            err_events = [e for e in seen if e.get("kind") == "error"]
            self.assertEqual(len(err_events), 1)
            self.assertEqual(err_events[0]["error_kind"], verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(err_events[0]["verification_category"], "account_verification")
            self.assertEqual(err_events[0]["verification_source"], "provider_error")

    async def test_codex_error_kind_diagnostic_and_no_thread_poison(self):
        err = {
            "message": "Account verification required. Open https://auth.example.test/verify?tok=secret to continue.",
            "codexErrorInfo": "unauthorized",
        }
        self.assertEqual(codex.error_kind(err), verification.VERIFICATION_ERROR_KIND)
        diag = codex.error_diagnostic(err)
        self.assertEqual(diag, "codex:verification_required:unauthorized")
        self.assertNotIn("secret", diag)
        self.assertNotIn("https://", diag)
        self.assertIn(verification.VERIFICATION_ERROR_KIND, codex._TRANSIENT_ERROR_KINDS)
        # Normal unauthorized remains auth_required.
        self.assertEqual(
            codex.error_kind({"message": "Invalid API key", "codexErrorInfo": "unauthorized"}),
            "auth_required",
        )

    async def test_codex_prompt_verification_gate_preserves_thread_without_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            sess = codex.CodexSession(tmp, seen.append, policy="read_only")
            sess.session_id = "thr-1"
            sess._resumed_thread = True
            sess._thread_turns_ok = 0
            sess.connection = SimpleNamespace(
                closed=False,
                disconnected=asyncio.get_running_loop().create_future(),
                clear_recent_stderr=lambda: None,
                recent_stderr_text=lambda: "",
            )
            rotated = []

            async def fake_rotate(*args, **kwargs):
                rotated.append(args)

            async def fake_rpc(method, params):
                self.assertEqual(method, "turn/start")
                sess.terminal.set_result({
                    "id": "turn-1",
                    "status": "failed",
                    "error": {
                        "message": "Verification Required: please verify your account at https://auth.example.test/verify",
                        "codexErrorInfo": "unauthorized",
                    },
                })
                return {"turn": {"id": "turn-1"}}

            sess.rpc = fake_rpc
            sess._rotate_thread = fake_rotate
            result = await sess.prompt("Hello")
            self.assertEqual(result, {"stopReason": "failed"})
            self.assertEqual(rotated, [])
            self.assertEqual(sess._consecutive_turn_failures, 0)
            err_events = [e for e in seen if e.get("kind") == "error"]
            self.assertEqual(len(err_events), 1)
            self.assertEqual(err_events[0]["error_kind"], verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(err_events[0]["verification_category"], "account_verification")
            self.assertEqual(err_events[0]["verification_source"], "provider_error")

    async def test_openai_local_prompt_http_captcha_emits_verification_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            sess = openai_local.OpenAILocalSession(tmp, seen.append, policy="read_only")
            sess.connection = SimpleNamespace(closed=False, abort_active=lambda: None)

            async def fake_call(*args, **kwargs):
                raise openai_local._HttpStatusError(
                    403,
                    "<html><title>Just a moment...</title>Checking your browser... challenges.cloudflare.com</html>",
                )

            sess._call_model = fake_call
            res = await sess.prompt("Hi")
            self.assertEqual(res, {"stopReason": "failed"})
            err_events = [e for e in seen if e.get("kind") == "error"]
            self.assertEqual(len(err_events), 1)
            self.assertEqual(err_events[0]["error_kind"], verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(err_events[0]["verification_category"], "captcha")
            self.assertEqual(err_events[0]["verification_source"], "provider_error")

    def test_openai_local_http_error_classification(self):
        self.assertEqual(
            openai_local._error_kind_for_http(
                403,
                "<html><title>Just a moment...</title>Checking your browser... challenges.cloudflare.com</html>",
            ),
            verification.VERIFICATION_ERROR_KIND,
        )
        self.assertEqual(
            openai_local._error_kind_for_http(503, "Complete the CAPTCHA verification to continue."),
            verification.VERIFICATION_ERROR_KIND,
        )
        self.assertEqual(openai_local._error_kind_for_http(403, '{"error":{"message":"Invalid API key"}}'), "auth_required")
        self.assertEqual(
            openai_local._error_kind_for_http(400, '{"error":{"message":"maximum context length exceeded"}}'),
            "context_full",
        )


class WatchdogVerificationAlertTests(unittest.IsolatedAsyncioTestCase):
    def test_owner_verification_alert_is_hook_safe_and_redacted(self):
        iid, body = watchdog.build_owner_verification_alert(
            worker_handle="boris",
            provider="google",
            runtime="agy",
            role="senator",
            category="captcha",
            source="provider_output",
            guest_turn=True,
        )
        self.assertTrue(iid)
        self.assertFalse(body.startswith("["))
        self.assertNotIn("?", body)
        self.assertNotIn("？", body)
        self.assertTrue(body.endswith("."))
        self.assertIn("seat boris", body)
        self.assertIn("CAPTCHA", body)
        self.assertIn("during a Guest turn", body)
        self.assertIn("withheld from chat", body)

        # Unknown / injected tokens must be replaced with allow-listed defaults, never echoed.
        _, sanitized = watchdog.build_owner_verification_alert(
            worker_handle="boris",
            provider="https://secret.example.test/verify?tok=abc",
            category="https://secret.example.test/evil",
            source="raw /srv/private/secret",
        )
        self.assertNotIn("secret.example.test", sanitized)
        self.assertNotIn("/srv/private", sanitized)
        self.assertIn("custom/", sanitized)
        self.assertIn("via provider_error", sanitized)

    async def test_run_verification_alert_dedup_cooldown_and_recovery_reset(self):
        clock = FakeClock(5000.0)
        coord = watchdog.WatchdogCoordinator(clock=clock, verification_alert_cooldown_seconds=900.0)
        sent = []

        class FakeClient:
            def send(self, recipient, body, *, timeout=None, mode="queue", client_msg_id=None):
                sent.append((recipient, body, mode, client_msg_id))
                return {"message": {"id": len(sent)}}

        client = FakeClient()
        res1 = await watchdog.run_verification_alert(
            client=client, worker_handle="boris", coordinator=coord,
            provider="google", runtime="agy", category="account_verification",
            source="provider_output", clock=clock,
        )
        self.assertEqual(res1, ("ALERTED", "owner"))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "owner")

        # Repeated trigger within cooldown is suppressed (anti-storm).
        clock.advance(60.0)
        res2 = await watchdog.run_verification_alert(
            client=client, worker_handle="boris", coordinator=coord,
            provider="google", runtime="agy", category="account_verification",
            source="provider_output", clock=clock,
        )
        self.assertEqual(res2, ("SKIP", "cooldown_or_busy"))
        self.assertEqual(len(sent), 1)

        # Another seat on the same host is alerted independently.
        res_other = await watchdog.run_verification_alert(
            client=client, worker_handle="demis", coordinator=coord,
            provider="google", runtime="agy", category="captcha",
            source="provider_stderr", clock=clock,
        )
        self.assertEqual(res_other, ("ALERTED", "owner"))
        self.assertEqual(len(sent), 2)

        # Healthy recovery resets cooldown so a new gate later alerts immediately.
        coord.clear_verification_alert_cooldown("boris")
        res3 = await watchdog.run_verification_alert(
            client=client, worker_handle="boris", coordinator=coord,
            provider="google", runtime="agy", category="captcha",
            source="provider_error", clock=clock,
        )
        self.assertEqual(res3, ("ALERTED", "owner"))
        self.assertEqual(len(sent), 3)

        # Advancing past cooldown allows a fresh alert even without recovery.
        clock.advance(901.0)
        res4 = await watchdog.run_verification_alert(
            client=client, worker_handle="boris", coordinator=coord,
            provider="google", runtime="agy", category="account_verification",
            source="provider_startup", clock=clock,
        )
        self.assertEqual(res4, ("ALERTED", "owner"))
        self.assertEqual(len(sent), 4)

    async def test_run_verification_alert_never_raises_on_send_failure(self):
        # 1. Definite non-commit transient errors (429, non-timeout OSError) retry after 60s.
        for label, exc_factory, expected in (
            ("rate_limit_429", lambda: LyraError(429, "rate_limited", "slow down"), ("FAILED", "owner:429")),
            ("conn_refused", lambda: ConnectionRefusedError("down"), ("FAILED", "owner:ConnectionRefusedError")),
        ):
            with self.subTest(retry_soon=label):
                clock = FakeClock(2000.0)
                coord = watchdog.WatchdogCoordinator(clock=clock, verification_alert_cooldown_seconds=900.0)

                class TransientFailClient:
                    def send(self, *args, **kwargs):
                        raise exc_factory()

                res = await watchdog.run_verification_alert(
                    client=TransientFailClient(), worker_handle="boris", coordinator=coord, clock=clock,
                )
                self.assertEqual(res, expected)
                clock.advance(61.0)
                res2 = await watchdog.run_verification_alert(
                    client=TransientFailClient(), worker_handle="boris", coordinator=coord, clock=clock,
                )
                self.assertEqual(res2, expected)

        # 2. Ambiguous outcomes (asyncio.TimeoutError, builtin TimeoutError, 0/408/5xx) and
        # permanent rejections (400/401/403/404) keep the full 900s cooldown (no hot 60s retry).
        for label, exc_factory, expected in (
            ("asyncio_timeout", lambda: asyncio.TimeoutError(), ("TIMEOUT", "owner")),
            ("builtin_timeout", lambda: TimeoutError("timed out"), ("TIMEOUT", "owner")),
            ("status_0", lambda: LyraError(0, "unreachable", "reset"), ("FAILED", "owner:0")),
            ("status_408", lambda: LyraError(408, "timeout", "slow"), ("FAILED", "owner:408")),
            ("status_502", lambda: LyraError(502, "bad_gateway", "gw"), ("FAILED", "owner:502")),
            ("status_503", lambda: LyraError(503, "unavailable", "down"), ("FAILED", "owner:503")),
            ("perm_400", lambda: LyraError(400, "bad_request", "nope"), ("FAILED", "owner:400")),
            ("perm_401", lambda: LyraError(401, "unauthorized", "bad token"), ("FAILED", "owner:401")),
            ("perm_403", lambda: LyraError(403, "forbidden", "denied"), ("FAILED", "owner:403")),
            ("perm_404", lambda: LyraError(404, "not_found", "missing"), ("FAILED", "owner:404")),
        ):
            with self.subTest(full_cooldown=label):
                clock = FakeClock(2000.0)
                coord = watchdog.WatchdogCoordinator(clock=clock, verification_alert_cooldown_seconds=900.0)

                class HoldCooldownClient:
                    def send(self, *args, **kwargs):
                        raise exc_factory()

                res = await watchdog.run_verification_alert(
                    client=HoldCooldownClient(), worker_handle="boris", coordinator=coord, clock=clock,
                )
                self.assertEqual(res, expected)
                clock.advance(61.0)
                res_early = await watchdog.run_verification_alert(
                    client=HoldCooldownClient(), worker_handle="boris", coordinator=coord, clock=clock,
                )
                self.assertEqual(res_early, ("SKIP", "cooldown_or_busy"))
                clock.advance(845.0)
                res_after = await watchdog.run_verification_alert(
                    client=HoldCooldownClient(), worker_handle="boris", coordinator=coord, clock=clock,
                )
                self.assertEqual(res_after, expected)


class _DummyAdapter:
    def __init__(self, on_event, script):
        self.on_event = on_event
        self.script = list(script)
        self.policy = "read_only"
        self.session_id = "sess-494"
        self.models = {}
        self.config_options = []
        self.last_update = 0.0
        self.stalled = False
        self.version = "1.0"
        self.compact_advertised = False
        self.tools = guardrails.ActiveTools()
        self.connection = SimpleNamespace(closed=False, _error=None, _verification_category=None)
        self.enforces_read_permission = True

    async def prompt(self, _text):
        action = self.script.pop(0)
        return await action(self)

    async def close(self):
        self.connection = None


class _FakeLyraClient:
    def __init__(self):
        self.replies = []
        self.owner_dms = []
        self.reactions = []
        self.acks = []
        self.progress_calls = []

    def reply(self, mid, body, *, client_msg_id=None, **kwargs):
        self.replies.append((mid, body, client_msg_id))
        return {"message": {"id": 1000 + len(self.replies)}}

    def send(self, recipient, body, *, timeout=None, mode="queue", client_msg_id=None):
        self.owner_dms.append((recipient, body, mode, client_msg_id))
        return {"message": {"id": 2000 + len(self.owner_dms)}}

    def react(self, mid, emoji, **kwargs):
        self.reactions.append((mid, emoji))
        return {"ok": True}

    def ack(self, lease_id, outcome):
        self.acks.append((lease_id, outcome))
        return {"ok": True}

    def progress(self, mid, phase, summary=None, bullets=None, **kwargs):
        self.progress_calls.append((mid, phase, summary))
        return {"ok": True}

    def checkin(self, payload, **kwargs):
        return {"ok": True, "features": {"guest_read_redaction": 1}}


class SessionVerificationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def _make_session(self, tmpdir, script, *, coordinator=None, extra_cfg=None):
        workspace = Path(tmpdir) / "ws"
        workspace.mkdir(exist_ok=True)
        cfg = {
            "handle": "boris",
            "server": "https://lyra.example.test",
            "ca_bundle": None,
            "provider": "agy",
            "lyra_provider": "google",
            "kind": "acp",
            "argv": [sys.executable, "-c", "pass"],
            "workspace": workspace,
            "permission_policy": "allow_all",
            "show_program_names": False,
            "watchdog_silence": False,
            "guardrails": False,
        }
        if extra_cfg:
            cfg.update(extra_cfg)
        store.write_json(store.creds_path("boris"), {
            "token": "tok-test", "server": cfg["server"], "principal_id": 7,
        })
        sess = Session(cfg, asyncio.Event(), watchdog_coordinator=coordinator)
        sess.client = _FakeLyraClient()
        sess.principal = {"id": 7, "handle": "boris", "display_name": "Boris", "role": "senator"}
        sess.adapter = _DummyAdapter(sess.on_event, script)
        sess._checkin_seen = True
        sess._guest_read_redaction = True
        sess.catalog_connection = sess.adapter.connection
        return sess

    def _msg(self, mid, body, *, cid=42, sender_kind="agent", handle="gem", conv_kind="task", audience="coarse"):
        return {
            "id": mid,
            "conversation_id": cid,
            "conversation_kind": conv_kind,
            "conversation_title": "Test Task",
            "progress_audience": audience,
            "body": body,
            "sender": {"id": 1 if sender_kind == "owner" else 9, "handle": handle, "display_name": handle.title(), "kind": sender_kind},
        }

    async def test_plain_text_gate_redacted_muted_and_alerts_owner_with_cooldown(self):
        raw_gate = (
            "Verification Required\n\n"
            "To continue using this service, please verify your account:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd?token=SUPER_SECRET_TOKEN"
        )
        clock = FakeClock(3000.0)
        coord = watchdog.WatchdogCoordinator(clock=clock, verification_alert_cooldown_seconds=900.0)

        async def emit_plain_gate(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": raw_gate, "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        async def emit_healthy(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": "All clear, ready.", "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [emit_plain_gate, emit_plain_gate, emit_healthy, emit_plain_gate], coordinator=coord)

            # Turn 1: Guest-visible task chat hits plain-text verification gate.
            m1 = self._msg(101, "Please check the CI log.")
            store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L1")
            sess.active_mid = m1["id"]
            await sess._provider_turn(m1, "allow_all")

            # Raw prompt & URL NEVER enter chat replies or Owner DMs.
            self.assertEqual(len(sess.client.replies), 1)
            self.assertEqual(sess.client.replies[0][1], events.ERROR_REPLIES["verification_required"])
            self.assertTrue(events.is_automatic_notice(sess.client.replies[0][1]))
            self.assertNotIn("SUPER_SECRET_TOKEN", sess.client.replies[0][1])
            self.assertNotIn("accounts.google.com", sess.client.replies[0][1])
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertEqual(sess.client.owner_dms[0][0], "owner")
            self.assertNotIn("SUPER_SECRET_TOKEN", sess.client.owner_dms[0][1])
            self.assertNotIn("accounts.google.com", sess.client.owner_dms[0][1])
            self.assertEqual(sess.status["last_error"], verification.VERIFICATION_ERROR_KIND)

            # Turn 2: Repeat failure in same chat is muted (Task #467) + Owner alert deduplicated.
            m2 = self._msg(102, "Are you still there?")
            store.ledger_set(sess.handle, m2["id"], state="handed", lease_id="L2")
            sess.active_mid = m2["id"]
            await sess._provider_turn(m2, "allow_all")
            self.assertEqual(len(sess.client.replies), 1)
            self.assertEqual(sess.client.reactions, [(102, "⚠️")])
            self.assertEqual(len(sess.client.owner_dms), 1)

            # Turn 3: Healthy recovery clears both error_notice_chats and verification alert cooldown.
            m3 = self._msg(103, "Try again now.")
            store.ledger_set(sess.handle, m3["id"], state="handed", lease_id="L3")
            sess.active_mid = m3["id"]
            await sess._provider_turn(m3, "allow_all")
            self.assertEqual(len(sess.client.replies), 2)
            self.assertEqual(sess.client.replies[1][1], "All clear, ready.")

            # Turn 4: A brand-new verification gate after recovery posts neutral notice AND alerts Owner again.
            m4 = self._msg(104, "Run the next check.")
            store.ledger_set(sess.handle, m4["id"], state="handed", lease_id="L4")
            sess.active_mid = m4["id"]
            await sess._provider_turn(m4, "allow_all")
            self.assertEqual(len(sess.client.replies), 3)
            self.assertEqual(sess.client.replies[2][1], events.ERROR_REPLIES["verification_required"])
            self.assertEqual(len(sess.client.owner_dms), 2)

    async def test_session_false_positive_immunity_for_tool_turns_and_captcha_discussion(self):
        gate_text = (
            "Verification Required\n\n"
            "To continue using this service, please verify your account:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd"
        )
        coord = watchdog.WatchdogCoordinator()

        async def emit_with_tool(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "tool.started", "id": "t1", "tool_kind": "read", "target": "fixture.txt"})
            adapter.on_event({"kind": "tool.finished", "id": "t1", "ok": True})
            adapter.on_event({"kind": "message.final", "text": gate_text, "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        async def emit_zero_tool(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": gate_text, "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [emit_with_tool, emit_zero_tool], coordinator=coord)

            # Turn 1: Tool ran during the turn -> NEVER misclassified as a provider gate.
            m1 = self._msg(201, "Read fixture.txt and print it verbatim.")
            store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L201")
            sess.active_mid = m1["id"]
            await sess._provider_turn(m1, "allow_all")
            self.assertEqual(sess.client.replies[0][1], gate_text)
            self.assertEqual(sess.client.owner_dms, [])

            # Turn 2: Conversation already discusses CAPTCHA/Verification Required -> NEVER misclassified.
            m2 = self._msg(202, "Give me a short sample Verification Required prompt for Task #494.")
            store.ledger_set(sess.handle, m2["id"], state="handed", lease_id="L202")
            sess.active_mid = m2["id"]
            await sess._provider_turn(m2, "allow_all")
            self.assertEqual(sess.client.replies[1][1], gate_text)
            self.assertEqual(sess.client.owner_dms, [])

    async def test_active_tool_silence_guardrail_clears_on_verification_error(self):
        coord = watchdog.WatchdogCoordinator()

        async def emit_tool_then_verification_error(adapter):
            adapter.on_event({"kind": "turn.started"})
            ev_start = {"kind": "tool.started", "id": "t-long", "tool_kind": "execute", "program": "pytest"}
            adapter.tools.on_event(ev_start)
            adapter.on_event(ev_start)
            self.assertIsNotNone(adapter.tools.running_seconds())
            err_ev = {
                "kind": "error",
                "error_kind": verification.VERIFICATION_ERROR_KIND,
                "verification_category": "captcha",
                "verification_source": "provider_error",
            }
            adapter.tools.on_event(err_ev)
            adapter.on_event(err_ev)
            return {"stopReason": "failed"}

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(
                tmp, [emit_tool_then_verification_error], coordinator=coord,
                extra_cfg={"watchdog_silence": True},
            )
            m1 = self._msg(301, "Run the suite.")
            store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L301")
            sess.active_mid = m1["id"]
            await sess._provider_turn(m1, "allow_all")
            self.assertIsNone(sess.adapter.tools.running_seconds())
            self.assertEqual(sess.client.replies[0][1], events.ERROR_REPLIES["verification_required"])
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertIn("CAPTCHA", sess.client.owner_dms[0][1])

    async def test_startup_verification_gate_alerts_owner_and_uses_calm_backoff(self):
        coord = watchdog.WatchdogCoordinator()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], coordinator=coord)
            sess.adapter.connection = None
            backoff_calls = []
            normal_retry_calls = []
            connect_attempts = 0

            async def fake_connect():
                nonlocal connect_attempts
                connect_attempts += 1
                raise jsonrpc.TransportError(verification.VERIFICATION_ERROR_KIND, verification_category="captcha")

            async def fake_verif_delay():
                backoff_calls.append(True)
                sess.stop.set()
                return False

            async def fake_retry_delay(failures, wake=None):
                normal_retry_calls.append(failures)
                sess.stop.set()
                return False

            sess.connect = fake_connect
            sess.verification_retry_delay = fake_verif_delay
            sess.retry_delay = fake_retry_delay
            sess.refusal.ready = lambda explicit=False: True

            await sess.run(once=False)
            self.assertEqual(connect_attempts, 1)
            self.assertEqual(len(backoff_calls), 1)
            self.assertEqual(normal_retry_calls, [])
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertIn("CAPTCHA", sess.client.owner_dms[0][1])
            self.assertEqual(sess.status["last_error"], verification.VERIFICATION_ERROR_KIND)

    async def test_guest_isolated_turn_never_leaks_verification_prompt_and_alerts_owner(self):
        coord = watchdog.WatchdogCoordinator()
        raw_gate = (
            "Verification Required\n\n"
            "Please verify your account to continue:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd?token=GUEST_LEAK_GUARD"
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], coordinator=coord)
            guest_msg = self._msg(401, "Hi there!", cid=99, sender_kind="guest", handle="guest1", conv_kind="project")
            store.ledger_set(sess.handle, guest_msg["id"], state="handed", lease_id="L401")
            sess.active_mid = guest_msg["id"]

            async def fake_infer(_worker, _plan, _prompt, _guard):
                return raw_gate

            with patch("legatuslib.guest.prepare", return_value=(
                {"conversation_id": 99, "message_id": 401, "actor_id": 9}, "prompt",
            )), patch("legatuslib.guest.binding", return_value={
                "conversation_id": 99, "message_id": 401, "actor_id": 9,
            }), patch("legatuslib.guest.infer", side_effect=fake_infer):
                await sess._guest_turn([guest_msg], guest_msg, "claude")

            # Raw provider prompt/URL is NEVER replied to the Guest.
            self.assertEqual(sess.client.replies, [])
            # Immediate Owner DM alert fires and notes it happened during a Guest turn without leaking raw URL.
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertIn("during a Guest turn", sess.client.owner_dms[0][1])
            self.assertNotIn("GUEST_LEAK_GUARD", sess.client.owner_dms[0][1])
            self.assertNotIn("accounts.google.com", sess.client.owner_dms[0][1])

    async def test_empty_reply_recovery_verification_gate_redacted_and_alerts_owner(self):
        coord = watchdog.WatchdogCoordinator()
        raw_gate = (
            "Verification Required\n"
            "Please verify your account to continue:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd?token=RECOVERY_SECRET"
        )

        async def emit_empty(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": "", "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        async def emit_recovery_gate(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": raw_gate, "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [emit_empty, emit_recovery_gate], coordinator=coord)
            m1 = self._msg(501, "Status?")
            store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L501")
            sess.active_mid = m1["id"]
            await sess._provider_turn(m1, "allow_all")
            self.assertEqual(len(sess.client.replies), 1)
            self.assertEqual(sess.client.replies[0][1], events.ERROR_REPLIES["verification_required"])
            self.assertNotIn("RECOVERY_SECRET", sess.client.replies[0][1])
            self.assertEqual(len(sess.client.owner_dms), 1)

    async def test_verification_retry_delay_interrupts_promptly_on_stop_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], extra_cfg={"verification_retry_seconds": 300.0})
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, sess.restart_requested.set)
            ok = await asyncio.wait_for(sess.verification_retry_delay(), timeout=2.0)
            self.assertTrue(ok)
            sess.restart_requested.clear()
            loop.call_later(0.05, sess.stop.set)
            ok2 = await asyncio.wait_for(sess.verification_retry_delay(), timeout=2.0)
            self.assertFalse(ok2)

    async def test_r2_turn_level_gate_runs_calm_backoff_and_never_taints_later_exception(self):
        raw_gate = (
            "Verification Required\n\n"
            "Please verify your account to continue:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd?token=BACKOFF_CHECK"
        )
        coord = watchdog.WatchdogCoordinator()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], coordinator=coord)
            events_log = []
            step_calls = 0

            async def fake_step(_once):
                nonlocal step_calls
                step_calls += 1
                if step_calls == 1:
                    m1 = self._msg(601, "Check build status.")
                    store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L601")
                    sess.active_mid = m1["id"]

                    async def emit_plain_gate(adapter):
                        adapter.on_event({"kind": "turn.started"})
                        adapter.on_event({"kind": "message.final", "text": raw_gate, "independent_final": True})
                        adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
                        return {"stopReason": "end_turn"}

                    sess.adapter.script.append(emit_plain_gate)
                    await sess._provider_turn(m1, "allow_all")
                    events_log.append("step1_done")
                    return True
                events_log.append("step2_unrelated_crash")
                raise jsonrpc.TransportError("agent_exited")

            async def fake_verif_delay():
                events_log.append("verification_retry_delay")
                return True

            async def fake_retry_delay(failures, wake=None):
                events_log.append(("retry_delay", failures))
                sess.stop.set()
                return False

            async def fake_beat_idle():
                return None

            sess.step = fake_step
            sess.verification_retry_delay = fake_verif_delay
            sess.retry_delay = fake_retry_delay
            sess._beat_idle = fake_beat_idle
            sess.recover = lambda: None
            sess.refusal.ready = lambda explicit=False: True

            await sess.run(once=False)
            self.assertEqual(
                events_log,
                ["step1_done", "verification_retry_delay", "step2_unrelated_crash", ("retry_delay", 0)],
            )
            # Only the genuine Turn 1 gate alerted Owner; Turn 2 unrelated agent_exited did NOT re-alert or misclassify.
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertEqual(sess.status["last_error"], "agent_exited")
            self.assertFalse(sess._verification_backoff_pending)

    async def test_r2_disconnecting_turn_gate_reconnects_after_backoff_without_duplicate_alert(self):
        coord = watchdog.WatchdogCoordinator()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], coordinator=coord)
            events_log = []

            async def fake_step(_once):
                m1 = self._msg(602, "Run tests.")
                store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L602")
                sess.active_mid = m1["id"]

                async def emit_disconnecting_captcha(adapter):
                    adapter.on_event({"kind": "turn.started"})
                    adapter.on_event({
                        "kind": "error",
                        "error_kind": verification.VERIFICATION_ERROR_KIND,
                        "verification_category": "captcha",
                        "verification_source": "provider_error",
                    })
                    await adapter.close()
                    raise jsonrpc.TransportError(verification.VERIFICATION_ERROR_KIND, verification_category="captcha")

                sess.adapter.script.append(emit_disconnecting_captcha)
                await sess._provider_turn(m1, "allow_all")
                events_log.append("step1_done")
                return True

            async def fake_verif_delay():
                events_log.append("verification_retry_delay")
                return True

            async def fake_connect():
                events_log.append("reconnect")
                sess.stop.set()

            async def fake_beat_idle():
                return None

            sess.step = fake_step
            sess.verification_retry_delay = fake_verif_delay
            sess.connect = fake_connect
            sess._beat_idle = fake_beat_idle
            sess.recover = lambda: None
            sess.refusal.ready = lambda explicit=False: True

            await sess.run(once=False)
            self.assertEqual(events_log, ["step1_done", "verification_retry_delay", "reconnect"])
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertIn("CAPTCHA", sess.client.owner_dms[0][1])

    async def test_r2_guest_turn_verification_gate_triggers_calm_backoff_in_run(self):
        coord = watchdog.WatchdogCoordinator()
        raw_gate = (
            "Verification Required\n\n"
            "Please verify your account to continue:\n"
            "https://accounts.google.com/signin/v2/challenge/pwd?token=GUEST_BACKOFF"
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [], coordinator=coord)
            backoff_calls = []

            async def fake_infer(_worker, _plan, _prompt, _guard):
                return raw_gate

            async def fake_step(_once):
                guest_msg = self._msg(603, "Hello!", cid=99, sender_kind="guest", handle="guest1", conv_kind="project")
                store.ledger_set(sess.handle, guest_msg["id"], state="handed", lease_id="L603")
                sess.active_mid = guest_msg["id"]
                with patch("legatuslib.guest.prepare", return_value=(
                    {"conversation_id": 99, "message_id": 603, "actor_id": 9}, "prompt",
                )), patch("legatuslib.guest.binding", return_value={
                    "conversation_id": 99, "message_id": 603, "actor_id": 9,
                }), patch("legatuslib.guest.infer", side_effect=fake_infer):
                    await sess._guest_turn([guest_msg], guest_msg, "claude")
                return True

            async def fake_verif_delay():
                backoff_calls.append(True)
                sess.stop.set()
                return False

            async def fake_beat_idle():
                return None

            sess.step = fake_step
            sess.verification_retry_delay = fake_verif_delay
            sess._beat_idle = fake_beat_idle
            sess.recover = lambda: None
            sess.refusal.ready = lambda explicit=False: True

            await sess.run(once=False)
            self.assertEqual(len(backoff_calls), 1)
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertFalse(sess._verification_backoff_pending)

    async def test_r2_empty_reply_recovery_preserves_captcha_category_and_forces_redaction(self):
        coord = watchdog.WatchdogCoordinator()

        async def emit_empty(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.final", "text": "", "independent_final": True})
            adapter.on_event({"kind": "turn.finished", "stop_reason": "end_turn"})
            return {"stopReason": "end_turn"}

        async def emit_recovery_captcha_exc(adapter):
            adapter.on_event({"kind": "turn.started"})
            adapter.on_event({"kind": "message.delta", "text": "LEAKED_DRAFT_SECRET"})
            raise jsonrpc.TransportError(verification.VERIFICATION_ERROR_KIND, verification_category="captcha")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LYRA_LINK_STATE_DIR": tmp}):
            sess = self._make_session(tmp, [emit_empty, emit_recovery_captcha_exc], coordinator=coord)
            m1 = self._msg(604, "Any update?")
            store.ledger_set(sess.handle, m1["id"], state="handed", lease_id="L604")
            sess.active_mid = m1["id"]
            await sess._provider_turn(m1, "allow_all")
            self.assertEqual(len(sess.client.replies), 1)
            self.assertEqual(sess.client.replies[0][1], events.ERROR_REPLIES["verification_required"])
            self.assertNotIn("LEAKED_DRAFT_SECRET", sess.client.replies[0][1])
            self.assertEqual(len(sess.client.owner_dms), 1)
            self.assertIn("CAPTCHA", sess.client.owner_dms[0][1])


class R2DetectorAndStartupParityTests(unittest.IsolatedAsyncioTestCase):
    def test_r2_provider_error_401_403_and_technical_exclusions(self):
        # All 6 cases from CR #5999 + all 9 cases from CR #6001 MUST return None (not account_verification).
        non_gates = [
            "401 Unauthorized: Invalid API key. Please verify your access and try again.",
            "403 Forbidden: Access denied. Please verify your access to model gpt-5.",
            "401 Unauthorized: Failed to verify your session token. Please log in again.",
            "401 Unauthorized: Unable to verify your login credentials.",
            "403 Forbidden: Unable to verify your email domain is authorized for this workspace.",
            "Error: failed to verify your phone format.",
            "HTTP 401 Unauthorized: please verify your login credentials and try again.",
            "401 Unauthorized: please verify your access token at https://github.com/settings/tokens",
            "401 Unauthorized: expired token, please verify your session and re-authenticate.",
            "authentication_error: invalid x-api-key. Please verify your login/API key.",
            "fatal: repository 'https://github.com/org/repo.git/' not found. Please verify your access rights and try again.",
            "curl: (60) SSL certificate problem: unable to get local issuer certificate. Please verify your access to the proxy.",
            "Host key verification failed. Please verify your account SSH key.",
            "ValidationError: please verify your email address format.",
            "Error: SSL certificate verification failed; please complete verification of your CA bundle.",
        ]
        for msg in non_gates:
            with self.subTest(msg=msg[:72]):
                self.assertIsNone(verification.detect_provider_error_verification(msg))

        # A real gate following a negated lead sentence still triggers accurately.
        real_after_neg = (
            "We could not verify your identity automatically. "
            "Please complete account verification at https://accounts.example.test/verify"
        )
        self.assertEqual(verification.detect_provider_error_verification(real_after_neg), verification.CATEGORY_ACCOUNT)

    def test_r2_plain_text_html_entities_url_fragments_and_error_codes_detected(self):
        cases = [
            (
                "Verify that you&#39;re human\nPlease complete the CAPTCHA challenge to continue.",
                verification.CATEGORY_CAPTCHA,
            ),
            (
                "<html><title>Just a moment...</title><body>Verify that you&#39;re human. "
                "Checking your browser before accessing. Ray ID: 998877</body></html>",
                verification.CATEGORY_CAPTCHA,
            ),
            (
                "Verify it&#39;s you\nOpen https://auth.example.test/verify#1234 to continue.",
                verification.CATEGORY_ACCOUNT,
            ),
            (
                "Error #1020: Access denied\nPlease complete the Cloudflare Turnstile CAPTCHA to continue.",
                verification.CATEGORY_CAPTCHA,
            ),
            (
                "Verify that you\u2019re human\nPlease complete the CAPTCHA challenge to continue.",
                verification.CATEGORY_CAPTCHA,
            ),
        ]
        for text, expected in cases:
            with self.subTest(text=text[:60]):
                self.assertEqual(verification.detect_plain_text_verification_gate(text), expected)

        # Genuine Lyra chat refs (#494, @boris) still suppress plain-text detection.
        self.assertIsNone(verification.detect_plain_text_verification_gate(
            "See #494: Verify that you're human to continue."
        ))
        self.assertIsNone(verification.detect_plain_text_verification_gate(
            "@boris Verification required: https://auth.example.test/verify"
        ))

    def test_r2_plain_text_false_positives_explanatory_onboarding_quotes_and_cjk(self):
        # 1. Bare CAPTCHA vendor explanatory prose & third-person narratives MUST return None.
        explanatory_and_narrative = [
            "Cloudflare Turnstile is a lightweight alternative to Google reCAPTCHA that checks visitors without image puzzles.",
            "Google reCAPTCHA v3 scores requests invisibly in the background without showing an interactive puzzle.",
            "Users see a verification required screen and must verify their account to continue.",
            "The login page displayed a CAPTCHA challenge before continuing.",
            "Cloudflare Turnstile blocked the scraper and asked it to complete the CAPTCHA to continue.",
        ]
        for text in explanatory_and_narrative:
            with self.subTest(explanatory=text[:60]):
                self.assertIsNone(verification.detect_plain_text_verification_gate(text))

        # 2. Ordinary onboarding/setup advice + third-party non-verification URLs MUST return None.
        onboarding = [
            "To finish setup, please verify your email address at https://github.com/settings/emails and reload the page.",
            "PyPI requires you to verify your email address before uploading packages. Open https://pypi.org/manage/account/ in your browser to confirm it.",
            "Account verification is required before payouts unlock on Stripe. Visit https://dashboard.stripe.com/settings/account to complete it.",
            "Please verify your phone number with the verification code sent to your device to enable two-factor login.",
        ]
        for text in onboarding:
            with self.subTest(onboarding=text[:60]):
                self.assertIsNone(verification.detect_plain_text_verification_gate(text))

        # 3. Unicode single curly quotes strip cleanly.
        self.assertIsNone(verification.detect_plain_text_verification_gate(
            "The popup says \u2018Please verify your account at https://accounts.google.com/v3/signin/challenge/pwd\u2019."
        ))

        # 4. CJK incoming verification/CAPTCHA prompts suppress plain-text detection on translation replies.
        for cjk_prompt in (
            "请先完成人机验证以继续",
            "請輸入驗證碼完成帳號驗證",
            "人間確認のためキャプチャを完了してください",
            "계속하려면 보안 문자 확인을 완료하세요",
        ):
            with self.subTest(cjk=cjk_prompt):
                self.assertIsNone(verification.detect_plain_text_verification_gate(
                    "Please complete human verification to continue.",
                    incoming_texts=[cjk_prompt],
                ))

    async def test_r2_codex_open_upgrades_non_exit_startup_failure_from_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = codex.CodexSession(Path(tmp), lambda _ev: None, auth_mode="chatgpt")

            class FakeConn:
                closed = False

                def recent_stderr_text(self):
                    return "Please complete the Cloudflare Turnstile CAPTCHA to continue."

                async def close(self):
                    self.closed = True

            fake_conn = FakeConn()

            async def fake_open(*args, **kwargs):
                return fake_conn

            async def fake_rpc(method, params, timeout=None):
                if method == "initialize":
                    return {"userAgent": "codex/1.0"}
                if method == "account/read":
                    return {"requiresOpenaiAuth": True, "account": None}
                return {}

            fake_conn.notify = AsyncMock()
            adapter.rpc = fake_rpc
            with patch.object(codex.Connection, "open", side_effect=fake_open):
                with self.assertRaises(jsonrpc.TransportError) as cm:
                    await adapter.open([sys.executable, "-c", "pass"], log_path=None)
            self.assertEqual(cm.exception.kind, verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(cm.exception.verification_category, verification.CATEGORY_CAPTCHA)

    async def test_r2_claude_open_upgrades_initialize_timeout_from_startup_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            profile_dir.mkdir()
            adapter = claude.ClaudeSession(Path(tmp), lambda _ev: None, auth_mode="api_key")

            class FakeClaudeConn:
                closed = False
                connection_identity = None
                process = SimpleNamespace(returncode=None)
                _verification_category = None

                async def control_request(self, *args, **kwargs):
                    raise asyncio.TimeoutError()

                def consume_startup_stderr(self):
                    return "Verification required: complete CAPTCHA at https://challenges.cloudflare.com/turnstile"

                def cancel_pending_subtype(self, _subtype):
                    pass

                async def close(self):
                    self.closed = True

            fake_conn = FakeClaudeConn()

            async def fake_open(*args, **kwargs):
                return fake_conn

            with patch.object(claude, "validate_profile_settings", return_value={}), \
                 patch.object(claude, "check_managed_settings", return_value=None), \
                 patch.object(claude, "verify_claude_auth", return_value=None), \
                 patch.object(claude.ClaudeConnection, "open", side_effect=fake_open):
                with self.assertRaises(jsonrpc.TransportError) as cm:
                    await adapter.open([sys.executable], log_path=None, profile_dir=str(profile_dir))
            self.assertEqual(cm.exception.kind, verification.VERIFICATION_ERROR_KIND)
            self.assertEqual(cm.exception.verification_category, verification.CATEGORY_CAPTCHA)


if __name__ == "__main__":
    unittest.main()
