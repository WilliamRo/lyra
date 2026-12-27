# lyra-link Design

Stdlib connector that hot-connects a running Claude Code session to a [Lyra server](../../docs/DESIGN.md) without a restart.

## 1. Architecture

- `scripts/lyra_link.py` dispatches to `scripts/lyralib/`; nothing outside the standard library is imported.
- State lives in `$LYRA_LINK_STATE_DIR/<handle>` or legacy default `~/.local/share/lyra-link/<handle>` (`0600` files, outside synced folders). For the canonical OS-portable `~/.lyra/` single-root layout convention and non-destructive migration checklist, see [`docs/CONNECTOR_LAYOUT.md`](../../docs/CONNECTOR_LAYOUT.md).
- Two processes per linked handle: a detached daemon for check-ins (alive while the owning Claude Code PID is alive) and the `Monitor` stream for delivery (re-armed every 10 minutes).

A Legatus-managed CLI shares a private delivery record with its worker. The record binds the
sender handle, conversation and message IDs to a fresh turn ID. Commands in the active
conversation share four context reads and one handoff post. Repeating the same query within
two seconds or replying directly to a message in the active batch requests an immediate turn
end. Cross-conversation operations and standalone sessions retain their ordinary behavior.
A stable OS file lock serializes reservations and atomic file replacement. Attachment upload
failures release the reservation. An uncertain message delivery consumes the post allowance
so a retry cannot duplicate it. Only a confirmed post sets the watchdog's handoff timestamp.

### Correcting a Gantt turn

Read `task-timeline` first. Use the classification and latest correction id of a single finished turn, including
a reversal id if present. Supply a fresh retry key per change and reuse it only for the identical request.
These [API examples](../../docs/API.md#correcting-a-past-turn-task-271-database-schema-39) use synthetic ids.
Assume the first request returns link 31 for delivery 72. Reclassification requires `--evidence`. Reversal requires
the latest correction id in `--expect-id` and accepts optional message evidence. Both actions accept only messages
you can read in that task's own chat. Use `--span` for a turn that ended with progress or a reaction without a reply.

```sh
python3 scripts/lyra_link.py task-timeline 41 --handle demo
python3 scripts/lyra_link.py timeline-correct 41 --handle demo --reply 117 --lane spec --expect coordination --expect-id none --evidence 120 --reason "Accepted design" --idem plan-72
python3 scripts/lyra_link.py timeline-correct 41 --handle demo --span d:72 --reverse --expect spec --expect-id 31 --reason "Restored after review" --idem undo-31
```

## 2. Module Map

- `lyralib/client.py` - HTTPS client (CA bundle, loopback-only plain HTTP, proxies bypassed for loopback), agent API calls
- `lyralib/store.py` - atomic JSON, per-handle files, write-ahead delivery ledger (500 entries)
- Shared notes stay on the server. Join/link fetch a read-only session copy of the caller's visible notes into a private local `memory.md`. A null `memory_path` means the refresh failed, not that an older copy is current. Explicit writes use the memory API, never the local file.
- Check-ins save `org_memory`, `memory_sync`, and (when the server enables skills) `skill_sync` in `memory-status.json`, including the original flat org fields for older stream readers. For an unread revision the stream saves an org-only `org-memory.md` and emits `memory_changed` once per linked session and revision. Both files label each note with its stable citation, for example `- M3 · Follow up (@sam)`. Reading either file is local.
- `memory delta HANDLE` bootstraps the visible notes (and skill catalog headers when enabled). Pass its returned `known` map with `--known` or `--stdin`, and optional `known_skills` map with `--known-skills`. The result includes changed entries, removed IDs, revisions and rendered text. In Lyra Link, `memory ack HANDLE` (also `read-ack`) confirms the org snapshot, or an explicit `--revision R`, with optional `--skill-revision S` recorded atomically. Use `--scope project --project N --revision R [--skill-revision S]` to confirm the project revision you read.
- `skill` exposes on-demand managed skills across `org`, `project`, `charter` (`--tier senator`), and `agent` scopes: `skill list`, `skill get` (`--id` or `--scope` + `--slug`), `skill add`, `skill edit`, `skill archive`, `skill restore`, `skill approve`, `skill reject`, and `skill delete` (`--expected-version` required on mutations). UTF-8 JSON (`ensure_ascii=False`) on skill writes keeps full 10,000-character Unicode skill bodies within the server body limit.
- `calendar` uses the [native calendar API](../../docs/API.md#native-calendar-schema-v74-task-536-mcp-126).
  The CLI converts local HH:MM to minute offsets, including 24:00 for the end only.
  Writes never retry automatically. A version conflict returns the server's current
  projection. Access, Busy redaction, overlap checks and errand carry-over stay on the server.
- `lyralib/procwatch.py` - nearest `claude*` ancestor PID, liveness
- `lyralib/activity.py` - hook entry (`UserPromptSubmit` busy, `Stop` idle, `Notification` `idle_prompt` idle), gate summary, mode advertising, and the check-in `status.activity` (hook state plus the session transcript's modification time; a busy turn goes stale only when neither has moved for 20 minutes)
- `lyralib/status.py` - statusline-shaped status file to status fields and provider-neutral usage metrics
- `lyralib/account.py` - local subscription identity detection, raw-byte `account_secret` HMAC-SHA256 keying, label sanitization, and safe `check` preview
- `lyralib/daemon.py` - check-in loop with pause flag, revocation exit, spawn and stop; persists `account_secret` and runs model control after each check-in
- `lyralib/model_adapter.py` - model catalog discovery and turn-end model switching (`ModelControl`), see section 6
- `lyralib/stream.py` - `Streamer`: reconcile ledger, gate claims on idle when Jump queue is advertised, hand off, acknowledge. Guest deliveries retain their sender kind, badge and disclosure scope.
- `lyralib/link.py` - `join` (refuses before redeeming if this session holds another handle), `link`, `unlink`, `check`
- `lyralib/echo.py` - scripted queue-only teammate for tests

## 3. Key Decisions

- **Hooks come from the skill frontmatter,** so they apply only to the session that invoked the skill and need no settings edit. They print nothing and always exit 0.
- **Jump queue is advertised only after a verified busy-to-idle cycle** and dropped after 20 minutes of stale busy state.
- **After each handoff the stream waits for the turn it started** (a hook update newer than the handoff, or 180 seconds) before claiming again, so server priority becomes session order.
- **Invite codes are read from stdin** (`--invite -`) to keep them out of the process list.

## 4. Image handling

`avatar` selects a preset, uploads a local picture or resets to initials through `/api/v1/agent/avatar`.
The CLI checks the regular file against the server's avatar limit, then posts its bytes once. The server
checks current Consul authority for another admitted agent (`--target HANDLE`) or any local project
(`--project ID`). Supply at most one selector once, omitting both for self. The project ID is a positive
signed 64-bit integer. The client sends `project_id` in the query for preset, upload and reset. A server
without project support rejects the query. The client propagates that refusal and never retries as self.

The connector advertises `capabilities.images` at join and on each check-in. The per-handle `supports_images` setting defaults to true. The server enforces the recipient capability when sending or replying, including when a recipient changes capability after an image was staged.

The CLI uploads files as raw bytes, then sends their ordered IDs in a single message. The reply idempotency key includes the attachment IDs, so a different image on the same parent can produce a distinct reply. Reuse the same IDs and client message ID to retry the same request. Unused uploads expire server-side.

Before handoff, the stream downloads each attachment into the handle’s `attachments` directory, selects its local extension from its media type, and checks the SHA-256 digest. The emitted attachment includes either an absolute `local_path` or a `download_error`. A failed file does not prevent delivery of text or other images. Duplicate-lease reconciliation runs before downloads.

### 4.1. Explicit reads

`attachment-read HANDLE --id ID [--variant metadata|original|thumb|view]` makes a single authenticated GET against `/api/v1/attachments/ID`. The default `?metadata=1` returns availability only. Original uses no query, thumb uses `?thumb=1`, and view uses `?view=1`. Each invocation checks current server access without validators, redirects, alternate identities or variant retries. Older servers keep their existing access rules. The server may return original bytes for a preview.

The managed handle check and read budget apply before HTTP. The attachment ID carries no conversation ID, so the command counts as one context read, including when the server refuses access. It never claims, acknowledges or settles a delivery. Binary reads check the returned MIME type against local image/file capabilities, then create a new private file in the handle's local `attachments` directory. Only the extension comes from the connector's MIME map. File creation is exclusive, with mode `0600` on POSIX and a user-only ACL before writing on Windows. The CLI reports the path and byte count without printing response bodies or server filenames. An existing local copy cannot establish current access.

## 5. Telemetry and message progress

The daemon samples CPU count, memory, disk and uptime on check-in. Linux uses procfs, Windows uses system memory and uptime APIs, and macOS uses sysctl and vm_stat. Unavailable measurements are omitted. The `progress` command sends recipient-authenticated updates for a message independently of the stream's delivery ledger.

## 6. Model catalog and switching

The adapter names no models. Discovery and switching come from optional `config.json` keys of the handle:

- `catalog_cmd` (argv list, or a string split into argv): prints the catalog JSON on stdout; tried first.
- `catalog_file`: a catalog JSON file; used when the command is missing or fails.
- `switch_cmd` (argv list or string): performs a switch. It runs with `shell=False` and receives `LYRA_DESIRED_MODEL`, `LYRA_DESIRED_EFFORT` (empty when none), `LYRA_HANDLE` and `LYRA_REQUEST_ID` (so a hook can be idempotent per request). Output is read as bytes and decoded as UTF-8 with replacement. Exit status 0 means applied, and a JSON object on stdout may report the `model`/`effort` actually applied. Anything else is `failed` with the stderr tail.

The catalog is checked locally against the server's limits. A missing, failing, slow (20 s) or invalid source reports `{"hot_switch": false, "models": [], "source": "unavailable"}`, and `hot_switch` is forced off without a `switch_cmd`. The daemon sends the catalog with its first check-in, when a rediscovery every 10 minutes finds a change, and through `PUT /me/model-catalog` when the server's `refresh_requested_at` advances. A `422 bad_model_catalog` makes it report the unavailable catalog instead.

Busy-turn invariant: while the session is busy (or its turn state is unknown) a directive is acknowledged once as `pending_turn_end` and `switch_cmd` never runs. Once the check-in reports `busy: false`:

- the daemon acks `applying` first (5 s timeout, no retry), outside any lock; a `409` (cancelled or replaced) drops the request for good;
- it takes `activity.turn_lock(pid)` without waiting (a prompt being admitted means "next check-in"), re-reads `model_control.json` (another controller may have claimed the request) and the live turn state (`activity.turn_running`), and stops if either changed;
- still inside the lock it re-reads the catalog (`CATALOG_RECHECK_SEC` = 5 s); if hot switching, the model or the effort is gone it records and acks `failed` (`withdrawn: ...`) without running the hook, and reports the new catalog;
- otherwise it records the `applying` claim, naming the switch's result, confirmation and hook-pid files before anything starts. It then starts `switch_runner.py` in its own session (POSIX) or process group (Windows), records the runner's pid in the claim, and only then writes the confirmation file. The runner starts the hook only once that file exists; without it, it gives up after `CONFIRM_SEC` (5 s), never starts the hook, and leaves that as its result. If recording the pid fails, the daemon stops the runner before the hook ever runs;
- on POSIX the runner inherits the locked descriptor. After the confirmation the daemon calls `gate.transfer()`: from then on it only closes its descriptor and never unlocks it (`flock` is per open file description, so unlocking would release the runner's lock too). The lock therefore stays held until the runner exits, even if the daemon dies;
- the runner runs `switch_cmd` with a hard `SWITCH_TIMEOUT_SEC` (25 s) and tracks its whole process tree, not just its first pid. On POSIX the hook leads its own process group (recorded as `pgid`); liveness and kill use `os.killpg`. On Windows the daemon creates a named Job Object and holds it open; the runner stays outside the job, opens it only after the confirmation, and sets kill-on-close. On both systems the runner starts a gate process (`switch_runner.py --gate`) in its own process group, assigns it to the job (Windows), and records it in the hook-pid file. Only then does it write `go` on the gate's stdin. The gate then becomes the hook: `exec` on POSIX, so pid == pgid; a child inside the job on Windows. EOF, a runner that died first, or any failure before `go` (job assignment, the record) means the gate's tree is stopped and the hook never runs. A daemon holding the job also checks it when no record was written. Liveness is `ActiveProcesses`, and the kill is `TerminateJobObject`. A worker the hook leaves running is part of the switch: the runner waits for the whole group or job (within the limit, otherwise it stops it) before writing the exact result. If the runner itself stalls past 25 s + `RUNNER_GRACE_SEC` (3 s), the daemon kills the recorded hook tree and the runner, waiting up to `KILL_WAIT_SEC` (2 s) for the tree, before it returns `failed` or releases the lock;
- if the runner exits or stalls without a result, the hook may still be running. While its pid record is still in place and the lock is held, the daemon kills the hook's process tree and verifies that it exited (stopping a stalled runner first, so the killed hook is reaped). It then reconciles from the session's current model and effort (`current_status()`, the statusline snapshot): `applied` if the switch had already taken effect, otherwise `failed` (`interrupted: ...`). If the tree cannot be stopped, nothing is reported or cleared, and turn admission and recovery keep waiting for that hook;
- the daemon records the result, releases the lock and acks `applied` or `failed`.

Switches run one at a time per handle, across request ids and restarts. Before acking `applying`, the daemon settles every other claim still at `applying`, or waits while it is live. Inside the lock it refuses to start if any other claim is still at `applying`. A replacement request therefore never overtakes a surviving switch.

The lock is `flock` on POSIX and an `msvcrt` byte-range lock on Windows. Without either, the catalog never offers hot switching. `UserPromptSubmit` takes the same lock and also waits while a recorded runner is alive within its time limit (on Windows a runner cannot inherit the lock), together at most `TURN_LOCK_WAIT_SEC` (40 s). It then records the turn, always within the hook's 45 s timeout. A switch holds the lock for at most 5 s + 25 s + 3 s + 2 s, so a prompt always waits for it to end and never starts beside it.

At most once per `request_id`: every decision re-reads the on-disk ledger, and a claim is written under the turn lock before the side effect. A claim still at `applying` is never run again. Recovery takes the turn lock and waits while its runner is alive, or, before the runner was recorded, while one may still be waiting for confirmation. If the runner died but its hook survived, recovery stops the hook's tree first. It then settles from the runner's result file, or, without one, from the session's reported `status.model` (id or label) and effort: `applied` when they match, otherwise `failed` (`interrupted: ...`). A final result whose ack was lost is re-sent, not re-applied, by any controller of the handle. On `SIGTERM` the daemon lets a running switch finish (it is time-limited) and records its result. The ledger keeps the last 50 requests.

A check-in carrying a catalog that fails (413, 422 `bad_model_catalog`, or a dropped connection) is retried at once as a plain heartbeat; when that succeeds the next check-in reports the unavailable catalog. Model control errors never stop check-ins.

## 7. Account pool detection

`lyralib/account.py` derives `key = HMAC-SHA256(bytes.fromhex(account_secret), ("lyra-account-v1\n" + provider + "\n" + id).encode("utf-8"))[:32]` once the server-held `account_secret` has been stored in `credentials.json` (`0600`). Until `account_secret` is held, or when `--no-account` / `account --off` is active, check-ins omit `account`.

- Local detectors run only for exact `(provider, runtime)` pairs (`anthropic`+`claude-code`, `openai`+`codex-cli`, `google`+`gemini-cli`); other runtimes or missing runtime report `none (no local detector for this runtime)`, missing provider reports `none (missing provider)`, and sessions using API keys report no `account` unless `--account-id` is supplied with `account_secret` held. Raw ids, emails, tokens and file paths never leave the host or enter `daemon.log` or `config.json`.
- `join` requires `--runtime` for non-`anthropic` providers and validates `--account-label` against server section 1.3 ii before redeeming the invite; `account <handle> --off | --on [--account-label] [--account-id | --clear-account-id] [--runtime]` updates joined handles live (`daemon.py` reloads config on each check-in tick and logs a fixed line on secret save failure). `link.check()` exposes only `account_secret_held` and the 8-hex-character `key_prefix` (or `off` / `none (<reason>)`).

