# Provider version operations

Task #148 implements DESIGN section 23 in the connector. No provider is upgraded by the watch.
Use a copy of each accepted binary in a versioned install directory. Keep the previous install until
the next successful roll. Configure one existing low-risk session as each provider's `canary_session`;
choose it with the host owner before operating this runbook. There is no built-in production handle.

Provider settings in private `host.json`:

```json
{
  "providers": {
    "agy": {
      "command": ["agy", "acp"],
      "version_cmd": ["agy", "--version"],
      "latest_cmd": ["provider-release-check", "agy"],
      "canary_session": "your-low-risk-session"
    }
  },
  "watch_handle": "your-existing-agent-handle",
  "watch_to": "owner"
}
```

`latest_cmd` is an operator-managed argv which prints a version token and exits. It must only query
release availability. For an npm-distributed provider it can be `npm view PACKAGE version` using the
actual installed package name. Interpreter launches require an explicit provider `version_cmd`.
Neither command uses a shell. Both have a ten-second timeout and discard output after parsing it.
Handshake versions take precedence, including Codex's userAgent token. A stored handshake observation
is reused for watch/accept only while its executable and launcher-script fingerprint matches.

## Disable automatic updates

| Provider | Host policy |
| --- | --- |
| agy | Legatus injects `AGY_CLI_DISABLE_AUTO_UPDATE=true`. The literal string `true` matters; see the [upstream report](https://github.com/google-antigravity/antigravity-cli/issues/1046). |
| Grok/xai | Legatus injects `GROK_DISABLE_AUTOUPDATER=1`, as documented for [headless agents](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md). |
| Kimi/moonshot | Legatus injects `KIMI_CODE_NO_AUTO_UPDATE=1` and `KIMI_CLI_NO_AUTO_UPDATE=1`. `agentInfo.version` (`kimi acp`) takes precedence with `["kimi", "--version"]` fallback; use a versioned standalone binary and daily watch. |
| Codex | Point `command[0]` to a pinned standalone native executable, outside any app-managed installation. Legatus launches direct stdio app-server, without the managed daemon or updater. `check_for_update_on_startup=false` suppresses startup update prompts in the profile; it is [an update-check setting](https://github.com/openai/codex/blob/main/codex-rs/config/src/config_toml.rs), not a pin for an external desktop updater. |
| Other ACP / future SDK | Record the provider-specific disable switch when adding the adapter. Until a switch is verified, use a versioned standalone install and daily watch. SDK adapters call `versions.sdk_check(package, SDK_SUPPORTED_MAJOR)` before opening and report their declared protocol. Task #144 owns the SDK adapter. |

The probe shares sign-in in place (`profile_dir` / `CODEX_HOME`) and creates a fresh thread. It never
copies credentials or resumes a live thread. Its scratch workspace/state are private and removed on
success, failure or Ctrl+C. A process kill can leave scratch state; the next probe cleans it before
starting. Provider-owned thread history remains under the provider's normal retention policy.

## Probe, review and roll

1. Bootstrap the installed provider: `legatus probe agy`. Exit 2 means no baseline. Review the printed
   shapes and step outcomes, then `legatus probe agy --accept RUN-ID --note 'initial reviewed baseline'`.
2. Install a candidate next to the accepted binary. Probe it without editing the live roster:
   `legatus probe agy --command-json '["agy-candidate","acp"]'`.
   An interpreter candidate can also use `--version-command-json '["node","candidate.js","--version"]'`.
   Exit 0 means complete/unchanged, 1 means changed, 2 means first baseline, and 3 means incomplete.
   Required failures, timeouts or interrupted runs never authorize acceptance. An unknown version
   cannot be accepted. `--show-unknown` reveals unknown protocol names only on two terminals; either
   redirected stream gives exit 4 with no output or side effects.
3. Review breaking versus additive diffs. A breaking diff stops the canary until an adapter fix goes
   through review. Record the additive reviewer's note at acceptance. Keep the exact run ID.
4. `legatus canary start agy --run RUN-ID --command-json '["agy-candidate","acp"]'` records the run ID
   and digest before changing the roster. The running host changes only the named canary's command
   and restarts it with the session drain. A busy turn can finish up to `drain_seconds`; after the
   deadline it is interrupted. Watch the canary file and `legatus status`.
   If the candidate probe used `--version-command-json`, pass that same option to canary start.
5. Three clean real turns within 24 hours pass. A failed turn, adapter exception, incompatible phase
   or timeout restores the canary's previous command and drains/restarts it. The record closes without
   accepting. Report that rollback in the task chat. Synthetic probe turns never count.
6. After a pass, `legatus canary roll agy` queues the candidate command for every session of this
   provider. Each drains independently. Wait for the canary record's `phase` to become `rolled`.
   Then `legatus probe agy --accept RUN-ID --note 'reviewer: additive fields reviewed'` publishes one
   pointer to an immutable snapshot and closes the canary. Another run of the same version cannot
   replace the pinned canary run. Current and previous snapshots are retained, plus the last ten runs.

`legatus restart HANDLE` drains just that session and authorizes one fresh handshake. An incompatible
provider otherwise remains stopped, including across host restarts. Its fingerprint is checked every
ten minutes; a changed executable, launcher script or version command output clears the refusal.
Doctor reports the installed/accepted versions, unknown/mismatch warnings and protocol failures.

## Daily watch

Schedule `legatus watch` once daily using the same private config/state environment as the host and
the absolute installed launcher selected by the release manager. Do not run the interactive provider
or install command from the scheduler. Typical scheduler settings:

| Host | Scheduler configuration |
| --- | --- |
| Linux | User systemd oneshot service: `ExecStart=python3 /configured/launcher.py watch`; timer `OnCalendar=daily`, `Persistent=true`. Set both `LYRA_LEGATUS_CONFIG` and `LYRA_LEGATUS_STATE_DIR` in the service. |
| macOS | User launchd job: `ProgramArguments=[python3, configured-launcher, watch]`, `StartCalendarInterval={Hour:9,Minute:0}`; set the two environment variables. |
| Windows | User Task Scheduler daily action: native Python, arguments `configured-launcher.py watch`; supply the host's service environment. Run hidden under the owning user. |

Watch has an exclusive lock; overlaps exit 0. It records separate `update_available` and
`unaccepted_install` occurrences. Pending occurrences retain their sender, recipient, text and UUID
across retries and configuration changes. A failed lookup sends nothing and changes no events.
Backlogs deliver oldest first. Only sent, closed occurrences older than thirty days are pruned.
The watch-state UUIDs rely on the board's sender-scoped `client_msg_id` idempotency; the connector
tests exercise a real isolated board that accepts a DM before the simulated local crash.

Validation: `python -m unittest discover -s connectors/legatus/scripts -p 'test_legatus*.py'` and the
existing lyra-link suite. All fixtures use temporary state, fake children and isolated test servers.
