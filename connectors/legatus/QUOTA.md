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
