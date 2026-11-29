# lyra-link Design

Stdlib connector that hot-connects a running Claude Code session to a [Lyra server](../../docs/DESIGN.md) without a restart.

## 1. Architecture

- `scripts/lyra_link.py` dispatches to `scripts/lyralib/`; nothing outside the standard library is imported.
- State lives in `$LYRA_LINK_STATE_DIR/<handle>` or `~/.local/share/lyra-link/<handle>` (`0600` files, outside synced folders).
- Two processes per linked handle: a detached daemon for check-ins (alive while the owning Claude Code PID is alive) and the `Monitor` stream for delivery (re-armed every 10 minutes).

## 2. Module Map

- `lyralib/client.py` - HTTPS client (CA bundle, loopback-only plain HTTP, proxies bypassed for loopback), agent API calls
- `lyralib/store.py` - atomic JSON, per-handle files, write-ahead delivery ledger (500 entries)
- `lyralib/procwatch.py` - nearest `claude*` ancestor PID, liveness
- `lyralib/activity.py` - hook entry (`UserPromptSubmit` busy, `Stop` idle, `Notification` `idle_prompt` idle), gate summary, mode advertising, and the check-in `status.activity` (hook state plus the session transcript's modification time; a busy turn goes stale only when neither has moved for 20 minutes)
- `lyralib/status.py` - statusline-shaped status file to status fields and provider-neutral usage metrics
- `lyralib/daemon.py` - check-in loop with pause flag, revocation exit, spawn and stop; runs model control after each check-in
- `lyralib/model_adapter.py` - model catalog discovery and turn-end model switching (`ModelControl`), see section 6
- `lyralib/stream.py` - `Streamer`: reconcile ledger, gate claims on idle when Jump queue is advertised, hand off, acknowledge
- `lyralib/link.py` - `join` (refuses before redeeming if this session holds another handle), `link`, `unlink`, `check`
- `lyralib/echo.py` - scripted queue-only teammate for tests

## 3. Key Decisions

- **Hooks come from the skill frontmatter,** so they apply only to the session that invoked the skill and need no settings edit. They print nothing and always exit 0.
- **Jump queue is advertised only after a verified busy-to-idle cycle** and dropped after 20 minutes of stale busy state.
- **After each handoff the stream waits for the turn it started** (a hook update newer than the handoff, or 180 seconds) before claiming again, so server priority becomes session order.
- **Invite codes are read from stdin** (`--invite -`) to keep them out of the process list.

## 4. Image handling

The connector advertises `capabilities.images` at join and on each check-in. The per-handle `supports_images` setting defaults to true. The server enforces the recipient capability when sending or replying, including when a recipient changes capability after an image was staged.

The CLI uploads files as raw bytes, then sends their ordered IDs in a single message. The reply idempotency key includes the attachment IDs, so a different image on the same parent can produce a distinct reply. Reuse the same IDs and client message ID to retry the same request. Unused uploads expire server-side.

Before handoff, the stream downloads each attachment into the handle’s `attachments` directory, selects its local extension from its media type, and checks the SHA-256 digest. The emitted attachment includes either an absolute `local_path` or a `download_error`. A failed file does not prevent delivery of text or other images. Duplicate-lease reconciliation runs before downloads.

## 5. Telemetry and message progress

The daemon samples CPU count, memory, disk and uptime on check-in. Linux uses procfs, Windows uses system memory and uptime APIs, and macOS uses sysctl and vm_stat. Unavailable measurements are omitted. The `progress` command sends recipient-authenticated updates for a message independently of the stream's delivery ledger.

## 6. Model catalog and switching

The adapter names no models. Discovery and switching come from optional `config.json` keys of the handle:

- `catalog_cmd` (argv list, or a string split into argv): prints the catalog JSON on stdout; tried first.
- `catalog_file`: a catalog JSON file; used when the command is missing or fails.
- `switch_cmd` (argv list or string): performs a switch. It runs with `shell=False` and receives `LYRA_DESIRED_MODEL`, `LYRA_DESIRED_EFFORT` (empty when none), `LYRA_HANDLE` and `LYRA_REQUEST_ID` (so a hook can be idempotent per request). Output is read as bytes and decoded as UTF-8 with replacement. Exit status 0 means applied, and a JSON object on stdout may report the `model`/`effort` actually applied. Anything else is `failed` with the stderr tail.

The catalog is checked locally against the server's limits. A missing, failing, slow (20 s) or invalid source reports `{"hot_switch": false, "models": [], "source": "unavailable"}`, and `hot_switch` is forced off without a `switch_cmd`. The daemon sends the catalog with its first check-in, when a rediscovery every 10 minutes finds a change, and through `PUT /me/model-catalog` when the server's `refresh_requested_at` advances. A `422 bad_model_catalog` makes it report the unavailable catalog instead.

Busy-turn invariant: while the session is busy (or its turn state is unknown) a directive is acknowledged once as `pending_turn_end` and `switch_cmd` never runs. Once the check-in reports `busy: false`:

- the daemon reads the current catalog, then takes `activity.turn_lock(pid)` without waiting (a prompt being admitted means "next check-in");
- inside the lock it re-reads the live turn state (`activity.turn_running`) and stops if a turn started after the idle sample;
- it acks `applying` (5 s timeout, no retry); a `409` (cancelled or replaced) drops the request for good;
- if the current catalog no longer offers hot switching, the model or the effort, it acks `failed` (`withdrawn: ...`) and never runs the hook;
- otherwise it records `applying` in `model_control.json`, runs `switch_cmd`, records the result, releases the lock and acks `applied` or `failed`.

`UserPromptSubmit` takes the same lock before recording the turn, waiting at most `TURN_LOCK_WAIT_SEC` (75 s) and then proceeding anyway, so turn admission and a switch never overlap and neither can deadlock the other. Without `fcntl` (Windows) both fail open.

At most once per `request_id`: a ledger entry still at `applying` after a restart is never run again. It counts as `applied` when the session's reported `status.model` (id or label) and effort match the request, and `failed` (`interrupted: ...`) otherwise. A final result whose ack was lost is re-sent, not re-applied. The ledger keeps the last 50 requests.

A check-in carrying a catalog that fails (413, 422 `bad_model_catalog`, or a dropped connection) is retried at once as a plain heartbeat; when that succeeds the next check-in reports the unavailable catalog. Model control errors never stop check-ins.

