# Native agy quota reporting

Install the server and connector from the same release. Existing hosts opt in to native polling by adding these fields to the agy provider in the private host configuration.

```json
{
  "command": ["agy", "acp"],
  "quota_cmd": ["agy", "-p", "/quota", "--output-format", "json"],
  "profile_arg": "--gemini-dir",
  "quota_interval_seconds": 180
}
```

Set each session's `profile_dir` to the profile it actually uses. A provider that selects its profile through an environment variable can set `profile_env`. Polling starts on the next host run. Each distinct local account gets one poll per interval. Unidentified profiles have separate caches. The minimum interval is 60 seconds.

1. Leave the per-session `account_report` setting at its default of `false`. Confirm the designated reporter's profile and expected pool on the board.
2. Check `legatus status` or `legatus doctor` on that reporter. Retire the pool's sidecar only after a native sample shows **fresh** and **accepted for pool** with the expected ID. A non-reporter's check-in can succeed while its usage is ignored. If the sample expires or the pool is unconfirmed, keep the sidecar.
3. After stopping that pool's sidecar, enable `"account_report": true` for one session. At its next start, the connector compares its assigned pool before and after the first account report. Confirm **account verified** and the board's detected member before enabling the next session.
4. If the handle moves, its account reports stop across restarts. The owner can restore the handle or merge the pools. Restore the old pool's sidecar while recovering coverage. The gap clears when the old pool's designated reporter gets a fresh native measurement accepted there. A replacement reporter can run on another host. An expired sample stops refreshing the board, which can still display its last value.

A missing profile identity can mean agy uses the OS keyring. Doctor reports this without displaying the email. A verified account is identified locally by eight hexadecimal characters. Only the opaque account key and its provider are sent in an account report.

## Moonshot / Kimi (Pool #3) zero-token quota

Kimi runs with `profile_env: "KIMI_CODE_HOME"` (`profile_arg: null`). Operators sign each isolated profile in out of band (`kimi login --region mainland-cn|global`) before starting Legatus; configure the zero-token quota helper on the `kimi` / `moonshot` provider:

```json
{
  "command": ["kimi", "acp"],
  "profile_env": "KIMI_CODE_HOME",
  "quota_cmd": ["python3", "/path/to/connectors/legatus/scripts/kimi_quota.py"],
  "quota_interval_seconds": 180
}
```

(Or invoke the configured Legatus entrypoint with `["legatus", "kimi-quota"]`.) The helper reads the region marker, `config.toml`, and `<KIMI_CODE_HOME>/credentials/<key>.json` in-process and issues `GET <region_base>/usages` without invoking an LLM turn, emitting metrics labeled `"5-hour window"`, `"Weekly window"`, and `"Monthly window"`. Bearer tokens and raw HTTP responses are never logged. Follow the staged cutover rule above: start with `"account_report": false` and retire the legacy bridge quota reporter only after the board accepts a fresh native sample for Pool #3.

### Refresh and recovery

Leave the CLI's region and profile settings in place. Each poll checks the selected OAuth credential's Unix `expires_at`. With less than 30 seconds remaining, it renews through the region's `/api/oauth/token` endpoint before reading usage. A token with no recorded expiry can still be used. If the first usage request returns HTTP 401, the helper renews and retries once. A configured API key is never sent to the token endpoint. The helper refuses redirects and requires HTTPS. Plain HTTP is reserved for loopback tests.

The helper shares the Kimi CLI's refresh lock at `<KIMI_CODE_HOME>/credentials/<key>.lock`. If the lock is busy, the poll ends without requesting a grant or writing credentials. The next scheduled poll tries again. The helper rechecks the credential under the lock and before replacement. It saves a validated token pair in the same directory with owner-only permissions (0600 on POSIX, a private ACL on Windows). A newer CLI credential takes precedence. No model request is made.

If quota stays stale after a rejected grant, sign in again as the profile owner, using the same `KIMI_CODE_HOME` and `kimi login --region mainland-cn` or `kimi login --region global` as appropriate. Run `legatus kimi-quota` in that profile and confirm the next scheduled sample is fresh on the board. A failed poll exits nonzero without printing credentials or response bodies. Never paste the credential file into a report.

## Grok / xAI unified credits

Grok defaults to `profile_env: "GROK_HOME"` (`profile_arg: null`, falling back to `~/.grok`). Sign in with the Grok CLI first, then configure the zero-token quota helper on the `grok` / `xai` provider:

```json
{
  "command": ["grok", "agent", "--no-leader", "--leader-socket", "{session_dir}/leader.sock", "stdio"],
  "profile_env": "GROK_HOME",
  "quota_cmd": ["python3", "/path/to/connectors/legatus/scripts/grok_quota.py"],
  "quota_interval_seconds": 180
}
```

(Or invoke the configured Legatus entrypoint with `["legatus", "grok-quota"]`.) The helper reads the latest unexpired `https://auth.x.ai::*` JWT from `<GROK_HOME>/auth.json` (or `~/.grok/auth.json` when unset) without refreshing tokens or reading refresh tokens, user IDs, team IDs, or emails, and queries `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits` with redirects disabled and a 64 KiB cap. It emits a single window metric (`"Weekly window"`, `"Monthly window"`, `"Daily window"`, or `"5-hour window"`) when `isUnifiedBillingUser` is true and the current period has not ended; `QuotaCache.latest()` drops any cached sample once its `resets_at` passes. Every grok session attaches its latest `usage` on check-in and the server keeps only the pool reporter's.

## Claude Code (Anthropic) idle zero-token quota

Claude Code (`kind: "claude"`, in both isolated `profile_dir` and single-user `profile: "host"` modes) uses **native in-connection quota reporting** (`native_quota = True`), with **no external `quota_cmd`**, **no credential file or OS Keychain reads**, and **zero model turns**. Configure the polling cadence on the Claude provider in `host.json`:

```json
{
  "kind": "claude",
  "command": ["claude"],
  "profile_dir": "/path/to/claude-profile",
  "quota_interval_seconds": 300
}
```

Single-user host-setup mode (§22.13) uses `"profile": "host"` instead of `"profile_dir"`. `quota_interval_seconds` defaults to `300` with a minimum of `300` seconds (host-level `quota_interval_seconds` below `300` floors to `300` when omitted on the Claude provider); setting `quota_cmd` or an explicit Claude `quota_interval_seconds < 300` is refused at config load.

While a Claude session is **idle**, Legatus sends an in-connection `control_request` (`subtype: "get_usage"`) over the attached `ClaudeConnection` at most once per `quota_interval_seconds` (deduplicated per local Anthropic account identity from `<profile_dir>/.claude.json` or host `~/.claude.json`, waiting `60`, `180`, `300`, `600`, `1200`, `2400` and then `3600` s after repeated errors). A session with queued messages first finishes one poll, for up to 10 s, when the shared sample is at least `480` s old. During an active model turn, `get_usage` is never sent, while Legatus continues consuming in-band `rate_limit_event` frames; `get_usage` never starts a model turn. A poll that a new turn cancels logs `Claude quota poll: cancelled` and may be retried 30 s after it was sent.

Allow-list parsing in v1 reads only the two main windows rendered on the board card: `rate_limits.five_hour` (`"5-hour window"`) and `rate_limits.seven_day` (`"Weekly window"`), preferring `utilization_precise`, falling back to `utilization`, and converting ISO-8601 `resets_at` to integer epoch seconds. `model_scoped`, `session`, `behaviors`, `extra_usage`, and raw responses are ignored/dropped immediately without logging. `rate_limits_available: false`, errors, timeouts, or malformed fields fail closed (never emitting a guessed sample), and expired windows (`resets_at <= now` or age `>= 600` s) are pruned individually rather than overwritten.

Because `get_usage` is undocumented, an explicit unsupported response is treated as a clean non-refusal no-sample state (`INFO ... quota unsupported` in `status` / `doctor`, no `Incompatible` refusal or restart, while in-band `rate_limit_event` reporting stays active), and CLI upgrades are gated through `legatus probe claude` alongside existing §23 version pinning and daily `legatus watch` (§23, §25). Follow the staged cutover rule above: start with `"account_report": false` until the board accepts a fresh native sample for the Anthropic pool; every Claude session attaches its latest verified `usage` on check-in and the server keeps only the pool reporter's.
