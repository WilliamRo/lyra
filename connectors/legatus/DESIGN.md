# Legatus: phase 1 implementation contract (core and ACP adapter)

Status: contract for Task #91, owned by deni. It implements phase 1 of `docs/design/LEGATUS_DESIGN.md` (branch `design/legatus`, PR #1). Base: live `e1d6c3b`. Python 3.9+ standard library only.

## 1. Purpose

Legatus runs headless agent sessions on a member's machine and connects each one to Lyra. Phase 1 drives Antigravity (`agy`) through ACP. The phase 2 Codex adapter and the later Claude adapter use the same core.

During a claimed provider turn the worker publishes a private, generation-scoped CLI record.
A successful handoff to the active conversation or two CLI refusals starts a grace period.
After 60 seconds with waiting deliveries or context usage of at least 80%, or 180 seconds
otherwise, the worker settles the turn through its existing cancellation and delivery path.
The queue sample uses the member's global waiting count when the project roster exposes it,
with recent waiting deliveries in the originating conversation as a lower bound otherwise.
Ordinary code and test execution never starts this timer. Successful compaction invalidates
the saved introduction version so the next delivery carries the identity and turn rules again.


## 2. Phase 1 scope

- **No server changes.** Each managed session is an ordinary Lyra agent principal, joined with its own one-time invite. It uses only existing endpoints:
  - check-in;
  - `POST /api/v1/deliveries/claim` and acks;
  - reply;
  - `PUT /messages/{id}/progress`;
  - `PUT /me/model-catalog` and the model-config acks.
- **In scope:**
  - one or more sessions per host;
  - the ACP adapter for `agy acp`;
  - the summaries-only privacy filter;
  - a host permission policy;
  - interrupt from the local CLI;
  - live model switching through the existing board flow.
- **Out of scope until phase 1b, which needs a server change:**
  - board interrupt and approval cards;
  - one principal per host;
  - raw output on demand.

## 3. Layout

```
connectors/legatus/
  DESIGN.md                 this contract
  scripts/legatus.py        CLI entry point
  scripts/legatuslib/
    __init__.py
    config.py               host config: load, validate, 0600 check
    jsonrpc.py              JSON-RPC 2.0 over a child process's stdio (framing, ids, notifications, timeouts)
    acp.py                  ACP v1 adapter on top of jsonrpc.py
    events.py               normalized event model + summary filter
    policy.py               permission policy for session/request_permission
    session.py              one managed session: Lyra side (claim/progress/reply/ack) <-> adapter
    host.py                 runs all sessions, signals, status file, local control socket
  scripts/fake_acp_agent.py scripted ACP agent used by the tests
  scripts/test_legatus.py   unit and integration tests
```

- **Lyra client:** `legatuslib` imports the connector's `lyralib` (`client.Client`, `store`, the lease ledger) from `../../lyra-link/scripts`. It does not copy it.
- **State:** legacy default lives under `~/.local/share/lyra-legatus/` (override: `LYRA_LEGATUS_STATE_DIR`), never in a synced folder. Credentials files are mode 0600. For the canonical OS-portable `~/.lyra/` single-root convention, safe migration checklist, and read-only fleet audit helper (`scripts/fleet_health_audit.py`), see [`docs/CONNECTOR_LAYOUT.md`](../../docs/CONNECTOR_LAYOUT.md).

## 4. Host config (`~/.config/lyra-legatus/host.json`, mode 0600)

The path can be overridden with `LYRA_LEGATUS_CONFIG`.

```json
{
  "server": "https://lyra.example",
  "providers": {"agy": {"command": ["agy", "acp"], "profile_dir": "~/.legatus/agy-profile"}},
  "workspaces": ["~/legatus-work"],
  "permission_policy": "read_only",
  "sessions": [{"handle": "agy-1", "provider": "agy", "workspace": "~/legatus-work/lyra"}]
}
```

- **Command:** `command` is argv, never a shell string. With `profile_dir` set, the adapter appends `--gemini-dir <profile_dir>`.
- **Workspaces:** a session's `workspace` must resolve inside one of `workspaces`; startup refuses otherwise. Owner-selected workspaces may reside in synced folders (such as Dropbox), while host settings (`host.json`), Legatus runtime state (`LYRA_LEGATUS_STATE_DIR`), default auto-created workspaces (`~/legatus/<handle>`), and provider profiles (`profile_dir`) must stay in private, non-synced directories. Workspace changes require a full host reload.
- **`permission_policy`:**
  - `deny_all`: always `reject_once`.
  - `read_only` (the default): `allow_once` for tool kinds `read`, `search` and `think`; `reject_once` for everything else.
  - `allow_all`: always `allow_once`; documented as unsafe.
  - The `allow_always` and `reject_always` options are never chosen in phase 1.

## 5. ACP adapter (`acp.py`)

- **Spawn:** the configured argv, with `cwd` set to the session workspace, `stdin`/`stdout` pipes and `stderr` captured to a rotating log file. No shell.
- **Handshake:** `initialize {protocolVersion: 1, clientCapabilities: {fs: {readTextFile: false, writeTextFile: false}, terminal: false}}`. The `agentCapabilities` and the auth methods from the reply are recorded.
- **Session:** `session/new {cwd, mcpServers: []}`, which yields the `sessionId` and, when the agent offers them, the models and modes. The id goes into state so `session/load` can resume it after a restart, when `loadSession` is advertised.
- **Turn:** one `session/prompt {sessionId, prompt: [{type: "text", text}]}` per claimed Lyra message. Its result carries the `stopReason`: `end_turn`, `max_tokens`, `max_turn_requests`, `refusal` or `cancelled`.
- **Updates:** every `session/update` notification goes to `events.normalize()`. Unknown `sessionUpdate` kinds are counted and ignored.
- **Permission requests:** `session/request_permission` (from the agent) is answered by `policy.decide(toolCall, options)` as `{outcome: {outcome: "selected", optionId}}`.
- **Interrupt:** a `session/cancel {sessionId}` notification. The in-flight prompt must then return `stopReason: cancelled`.
- **Model switch:** `session/set_model {sessionId, modelId}`, only when the session advertised models. Otherwise the capability flag is false and the board ack is `failed: unsupported`.
- **Robustness:**
  - The child exiting fails the turn with `error{kind: agent_exited}` and the session restarts with backoff (1, 2, 4, then 30 s at most).
  - Request timeout is 30 s for control calls. There is no timeout on `session/prompt` itself; a stall is detected by no updates for 10 min while no tool runs (§30), which produces a progress note.

## 6. Events and the summary filter (`events.py`)

- **Normalized kinds:**
  - `turn.started` and `turn.finished{stop_reason, usage}`;
  - visible agent-authored `message.delta{text}` and `message.final{text}`;
  - `tool.started{id, name, kind, target}` and `tool.finished{id, ok}`;
  - `plan{entries}`;
  - `approval.decided{id, tool, denied, policy}`;
  - `error{kind}`.
- Working progress uses the existing progress endpoint at most once every three seconds. The summary and an optional continuation bullet show the latest 300 UTF-16 units of visible agent prose. Progress includes up to four plan entries and the most recent tool calls (one bullet per call), up to twelve bullets total. A denial or failure ends the tool bullet with the outcome visible.
- Outbound replies and private progress preserve local accounts, hostnames, paths, private domains and addresses for turns sent entirely by the Owner in an `owner_agent` DM. Admitted `agent_agent`, `project` and `task` turns also preserve these details when the server advertises `features.guest_read_redaction: 1` at check-in. A missing or withdrawn capability restricts shared turns. Guest turns always use restricted replies and coarse public progress.
  Pending drafts carry the original turn's Guest, Owner DM and operational eligibility flags. Replay and hook repair require that eligibility and, outside Owner DMs, the current capability. Older drafts default to restricted. No secret list is persisted.
  Credential, PEM and private session tag filtering applies in every mode. Legacy progress and diagnostic prose retain their restricted path rendering.
  A value used only as a path component is preserved if it matches no recognized credential form and has not been learned as a secret.
  Progress can mask values based on shape or entropy alone. Final replies apply redaction based on recognized credential forms and explicit secret fields, so identifiers learned only by the progress heuristic remain visible.
  Suppressed progress leaves final replies available. Replies independently cap learned credentials and mask PEM blocks inline.
- On cancellation, refusal or error, discard buffered text and send a fixed outcome.
- **Targets:**
  - a file path is shown relative to the workspace;
  - anything outside the workspace becomes `<outside workspace>`;
  - text longer than 80 characters is cut with an ellipsis.
- **Never uploaded:** tool output content, terminal output or file contents.
- **Targets are sensitive (claude #4264):** never send an absolute path, a user name or a host name. When a target can't be made workspace-relative, send only the tool kind.

## 7. Session loop (`session.py`)

- Join and attached check-ins advertise queue and jump delivery. A jump takes priority on the next claim. The single-turn gate keeps the current ACP turn running to completion or cancellation. Detaching or stopping switches the advertised modes to queue only.
- **One loop per session:** claim (lease) → ack `handed` → prompt → progress while running → reply → ack `acked`. It is crash-safe through the connector's ledger semantics, so the same message id is never prompted twice on its own.
- Each ACP prompt starts with the authenticated Lyra sender, conversation, optional reply reference and guest restrictions, followed by a delimiter and the original message body. The first prompt in a new ACP session also introduces the signed-in principal and the platform's authority and privacy rules. A successfully loaded session retains its introduction.
- **Model catalog:** sent at start from the ACP models, as `[{id, label}]`. A model-config request is applied with `set_model` between turns, never mid-turn, and acked with the existing statuses, reusing `lyralib/model_adapter.py`'s ack flow.
- **Status file:** `status.json` per session holds phase, current message id, model, last error and stop reason. `legatus status` reads it.

## 8. CLI (`legatus.py`)

- **`legatus join <handle> --invite -`:** redeems the invite from stdin and stores the credentials for that session handle.
- **`legatus run`:** starts every configured session in the foreground; SIGTERM stops them cleanly. `--once` is for tests.
- **`legatus status`:** prints a table of the sessions.
- **`legatus interrupt <handle>`:** cancels the running turn, through the local control socket (a Unix socket, mode 0600).
- **`legatus stop`:** stops everything.

## 9. Tests (`test_legatus.py`, `python3 -B -m unittest`)

- **Unit:**
  - JSON-RPC framing: partial lines, interleaved notifications, error replies;
  - ACP handshake and capability flags;
  - normalization of each update kind;
  - the summary filter: relative paths, outside the workspace, truncation, no raw output;
  - the policy table;
  - config validation, including the workspace escape and the 0600 check.
- **Fake agent (`fake_acp_agent.py`):** a scripted stdio ACP agent driven by a JSON script. It covers chunks, a `read` tool call, an `edit` tool call that asks permission, `usage_update`, `set_model`, a slow turn that honours `session/cancel`, and a crash.
- **Integration:** a loopback `lyra-server` with a seeded owner and an invite, as in the connector's tests, plus `legatus run --once`. Owner message, then claim, prompt, progress PUTs, reply, ack. Then interrupt mid-turn, a model switch between turns, and an agent crash with restart.
- **No real profiles in tests (claude #4264, #4277):** every test sets `LYRA_LEGATUS_STATE_DIR`, `LYRA_LEGATUS_CONFIG` and a temporary `HOME`, and the fake agent ignores `--gemini-dir`. No test can read a developer's real `host.json` or `agy` profile.
- **Acceptance:** both existing suites stay green, CI needs no `agy` or accounts, and no uploaded payload contains fake raw tool output (asserted in the tests).

## 10. Live trial (milestone M4)

On the host William picks, with its owner's opt-in: `agy` installed and signed in, `legatus join` with an owner invite, then one task-chat round trip, an interrupt and a model switch, observed on the board.

## 11. Edge cases pinned before M1 (Demis #4300, accepted)

- **Bidirectional JSON-RPC:**
  - While a `session/prompt` is pending, the reader loop also serves agent-initiated requests such as `session/request_permission`, answering each one at once.
  - Any unknown agent request gets error `-32601 Method not found`, so the child never deadlocks.
  - Framing is NDJSON (UTF-8, one message per `\n`). Partial reads are buffered, blank lines skipped, and malformed lines logged and dropped. A line over 8 MiB is dropped with a logged error.
- **Fail-closed policy:**
  - Under `read_only`, a missing or unknown `toolCall.kind` is denied.
  - `allow_always` and `reject_always` are never selected.
  - If a deny finds no `reject_once` option, the answer is `{outcome: {outcome: "cancelled"}}`. It never falls back to an allow option.
- **Paths:**
  - Workspace roots and tool paths are compared after `os.path.realpath`, using `Path.relative_to` and never string prefixes, so sibling folders and symlinks can't escape.
  - Non-path targets (shell commands, search queries, URLs) are never echoed. The bullet carries only the tool kind. §17.9 makes an exception for `search` queries and `fetch` domains.
- **Turn state:**
  - `agent_message_chunk` text accumulates per turn into `message.final` on `end_turn`. The buffer resets on `cancelled` and on `agent_exited`, so partial text never leaks into the next turn.
  - On interrupt, `session/cancel` gets a 10 s grace period. After that the child is terminated (SIGTERM, then SIGKILL after 5 s) and restarted with backoff.
  - A cancelled turn posts a short "Stopped on request." reply and acks the delivery, so it isn't redelivered.
- **Modes:** `host.json`, the credential files and the control socket must satisfy `stat.S_IMODE(st.st_mode) & 0o077 == 0`. Startup refuses otherwise and names the file.

## 12. Phase 2: Codex adapter (`codex.py`, Task #101)

Status: locked contract for Task #101 (Wave 2, Owner #5358, #5547, #5579, #5705, #9345), reconciled by demis onto `553af07` (`live-20261205-130`, §§13–20 + Task #126 compaction + Task #128 labels) from dario's frozen §12 (`7ce4b48`) and sama's live Windows probe (#9391) on native desktop `codex.exe` `0.171.0-alpha.13.2`. No server change.

### 12.1 Interface choice and verified baseline

- **Chosen: `codex app-server` over stdio.** One long-lived process per session, with resumable threads, in-band turn interrupts, a model list with per-model reasoning efforts, in-band rate-limit reads, approval requests answered by the host policy, and native compaction. No Node runtime required.
- **Verified baseline (sama #9391):** native Windows desktop `codex.exe` (`0.171.0-alpha.13.2`, resolved via `Get-Command codex.exe`). Bare `codex` on Windows can resolve to an npm launcher wrapping an older vendor binary (`0.139.0`) whose catalog can be rejected by current accounts; hosts pin the verified native `codex.exe` executable and Legatus records `codex --version` in `status.json`.
- **Rejected:** `codex exec` (one process per prompt, no in-band interrupt or approval requests, fixed sandbox per run). `codex-acp` under `acp.py` remains Plan B if app-server ever proves unstable.

### 12.2 Host config (`config.py`)

```json
"providers": {
  "codex": {
    "kind": "codex",
    "command": ["codex.exe", "app-server"],
    "profile_env": "CODEX_HOME"
  }
}
```

- **`kind`:** `"acp"` (default, Wave 1 unchanged) or `"codex"`. Selects the adapter (`AcpSession` vs `CodexSession`) and reported `runtime` (`"acp"` vs `"codex-app-server"`).
- **`lyra_provider`:** defaults to `"openai"` for `kind: "codex"` (and provider key `"codex"` / `"openai"`).
- **`command`:** must be exactly `[<codex binary>, "app-server"]` with no extra arguments, and per-session `args` are refused for `kind: "codex"`, so config cannot inject `-c` overrides or a non-stdio `--listen` endpoint. The adapter appends `--listen stdio://` itself.
- **Windows executable rule:** `command[0]` must resolve (directly or via `shutil.which` with `PATHEXT`) to a `.exe` file. Startup refuses `.cmd`, `.bat` and `.ps1` shims and names the fix: point `command[0]` at the native `codex.exe`.
- **`profile_dir` (reconciled with §13.8 / §16.4):** optional. When omitted, sessions share the host's default signed-in `~/.codex` profile (matching `agy`). When set (provider-level or per-session, such as for isolated trials or separate accounts), it must exist, pass `check_private(directory=True)`, and is passed to the child as `CODEX_HOME` (`profile_env` defaults to `"CODEX_HOME"` for `codex`). Legatus never starts a login flow or copies credentials.
- **Child environment:** parent env + configured `env` + `CODEX_HOME` (when `profile_dir` is set) + `LYRA_LINK_STATE_DIR` (session CLI root, §13.6), with `LYRA_LEGATUS_STATE_DIR`, `LYRA_LEGATUS_CONFIG`, `OPENAI_API_KEY` and `CODEX_API_KEY` removed after configured `env` is merged (case-insensitively on Windows), so a stray API key cannot switch the session onto API billing outside its account pool.
- **`permission_policy`:** `read_only` (default), `deny_all`, `workspace_write`, `allow_all` or `full_access` (§12.6), set top-level or per-session (`sessions[].permission_policy`) and read only from local `host.json`.
- **`enforces_read_permission`:** defaults to `false` (§18.5), because Codex's sandbox allows full-disk reads.
- **`compact`:** optional boolean (default `true`), gating §12.8 native compaction advertisement.

### 12.3 Wire protocol (`jsonrpc.py`)

- **Framing:** NDJSON over stdio (`\n`-delimited UTF-8, normally capped at 8 MiB, with the saved-thread resume exception below). See §11 for bidirectional request handling and `-32601` for unknown agent requests.
- **`envelope="lite"` option on `jsonrpc.Connection`:** `codex app-server` neither sends nor expects `"jsonrpc": "2.0"` (verified #9391). With `envelope="lite"`:
  - outbound messages omit `"jsonrpc"`;
  - inbound messages may omit `"jsonrpc"` (and still accept it if present).
  ACP sessions keep the strict JSON-RPC 2.0 envelope unchanged.

### 12.4 Lifecycle (`codex.py`, §16.3, §20.2)

- **Spawn:** `[command[0], "app-server", "--listen", "stdio://"]`, `cwd=workspace`, env from §12.2, stderr to the per-session rotating log, no shell.
  - **Process tree:** on Windows, create the provider suspended with `CREATE_NO_WINDOW`, assign it to the Job Object, and resume its primary thread. The Job Object is configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (reusing `lyralib.switch_runner`'s helper) so closing the job terminates the provider process tree. On POSIX, `start_new_session=True` and `killpg` on forced kill.
- **Handshake (`experimentalApi: false` always):**
  1. `initialize {clientInfo: {name: "legatus", title: "Lyra Legatus", version}, capabilities: {experimentalApi: false}}` (30 s control timeout).
  2. `initialized` notification.
  3. `account/read`: if `account` is null and `requiresOpenaiAuth` is true, fail with `error{kind: "auth_required"}` and record a sign-in hint in `status.json`. Only account `type` and `planType` may be stored locally in `status.json`; `email`, `userId` and `accountId` are never stored, logged or sent.
  4. `model/list {includeHidden: false}` (follow `nextCursor` for at most 5 pages per discovery attempt). Discovery runs alongside thread startup and heartbeats, with one task per connection. Each batch retains its rows and continuation cursor. Further pages, a pending switch, or an explicit board refresh resume incomplete discovery with 1–30 seconds of backoff. A `-32601` response disables hot switching for that connection.
- **Thread open / resume:** persisted in `sessions/<handle>/codex-session.json` (owner-only): `thread_id`, `header_tag` (§13.11), `introduction_version` (§13.6, §15.2), `identity`, confirmed model/effort `selection` (§20.1), and compaction state.
  - On restart with a saved `thread_id` matching `identity`, call `thread/resume {threadId, cwd, sandbox, approvalPolicy, excludeTurns: true}`. The 0.174.0-alpha.17 stable protocol supports this metadata-only reply. With older providers, retry the same ID once without the option only if the provider explicitly rejects that field (0.139.0 requires the experimental API for it). A provider may also ignore the option and include its rollout.
  - Even with turns excluded, a long first message can produce a large `thread.preview`. Read all frames in 64 KiB chunks with an 8 MiB limit. At the first chunk over the limit, inspect at most the first 4 KiB for the app-server's top-level response ID and result/error field. Fail the identified pending request immediately and discard the rest through the newline. If the response ID follows the result, drain nested values while collecting a bounded outer JSON envelope and correlate the reply at the newline. Unidentified frames are logged and skipped.
  - A confirmed oversized resume success raises `codex_resume_frame_too_large`. Like a confirmed missing thread, it can start a replacement. The seat allows two automatic rotations per five minutes, with an additional limit of one oversized-resume rotation per ten minutes. A single atomic seat-state write records the reservation, retires the old ID and resets the introduction while retaining selection and compaction policy. A restarted worker can finish creating the replacement. Large errors, unrelated frames and plain transport timeouts preserve the saved thread.
- **Turn:** uses the existing `prepare_prompt` header, tag, attachment list and v3 introduction (§13.6, §13.11, §15.2).
  - Calls `turn/start` (30 s control timeout) with `threadId`, `input: [{type: "text", text}]`, explicit `sandboxPolicy` and `approvalPolicy` for the turn's sender tier (§12.6), and optional `model` and `effort` overrides (omitted when unset, never `null`).
  - Waiting for `turn/completed` has no request timeout; §5 stall detection (10 minutes without updates and without a running tool, §30) applies.
  - **Outcome & §18.4 resolve-once:**
    - Local `cancel()` requested: wording comes from `cancel_reason` (`interrupt` → `"Stopped on request."`; `shutdown` / §16.3 drain timeout → `"The host restarted before the turn could finish. Please send it again."`).
    - No local cancel and a permission was denied this turn: §13.2 denial reply (never cleared by `<no-reply>` or `interrupted`).
    - `turn.status == "completed"`: final answer text (§12.5), exact `<no-reply>` → 👍 (§15), or §13.3 fallback.
    - `turn.status == "interrupted"` (without local cancel or denial): resolve via §18.4 (final answer if any, else §13.3 fallback).
    - `turn.status == "failed"`: map `turn.error.codexErrorInfo` (both unit string variants and single-key object variants such as `{"httpConnectionFailed": {...}}`):

      | `codexErrorInfo` | kind |
      | --- | --- |
      | `usageLimitExceeded`, `rateLimitExceeded` | `quota` |
      | `unauthorized` | `auth_required` |
      | `contextWindowExceeded` | `context_full` |
      | `serverOverloaded`, `httpConnectionFailed`, `responseStream*` | `upstream` |
      | anything else | `model_error` |

      Log `error.message` and `additionalDetails` locally only; reply with a fixed short sentence per kind (never leaking `error.message`).
- **Interrupt:** `turn/interrupt {threadId, turnId}` (verified to return `{}` followed by `turn/completed` with `status: "interrupted"`, #9391). Same 10 s grace period, forced terminate-and-restart with backoff (1, 2, 4, max 30 s), and §16.3 drain integration as ACP.
- **Stop:** close child stdin first (verified EOF exits 0 within 5 s on Windows, #9391), wait up to 5 s, then terminate the Windows Job Object or send SIGTERM (5 s) → SIGKILL to the POSIX process group.
- **Board outages (§20.2):** transient board/network errors retry inside `Session.run()` without restarting a healthy `codex app-server` child; replies remain in `reply_pending` and deliver idempotently once on recovery.

### 12.5 Events and worksteps (`events.py`, `worksteps.py`, §13.3, §15, §17.8, #128)

Verified notification shapes (#9391): `turn/started` and `turn/completed` carry `{threadId, turn}`; `item/started` and `item/completed` carry `{threadId, turnId, item}`.

| Codex notification | Normalized event / effect |
| --- | --- |
| `turn/started` | `turn.started` |
| `turn/completed` | `turn.finished{stop_reason}` or `error{kind}` (§12.4) |
| `item/agentMessage/delta` | `message.delta` (live preview only, filtered via `OutboundText`) |
| `item/started`, `item/completed` (`agentMessage`) | final-answer candidate by `phase` (below) |
| `item/started`, `item/completed` (tool items) | `tool.started` / `tool.finished` + `worksteps.py` (below) |
| `item/completed` (`contextCompaction`) | terminal evidence for §12.8 compaction; no workstep bullet |
| `turn/plan/updated` | `plan{entries}` (never upload plan explanation) |
| `thread/tokenUsage/updated` | `context_pct` update (§12.8); `tokenUsage.total` growth becomes the turn's usage row (§27) |
| `account/rateLimits/updated` | in-band quota cache refresh (§12.8) |
| anything else | counted and ignored |

- **Final text & `<no-reply>`:** `agentMessage` items carry `phase` (`commentary`, `partial_answer`, `final_answer`; snake_case on the wire, verified #9391). The reply candidate is the last completed `final_answer` item, or the last completed `agentMessage` if none has `phase == "final_answer"`. Commentary stays on the host when a final answer exists. Step boundaries reset the answer buffer per §13.3, and exact `<no-reply>` triggers 👍 per §15.
- **Tool items** (`item.type`):
  - `commandExecution` → kind `execute`: pass raw command **locally only** into `worksteps.py` so owner/teammate turns get §17.8.1 sensitive-value extraction and §17.8.2 safe command labels + program tag pill, while guest turns stay coarse ("Ran a command", no tag). Never upload `command`, `cwd`, `aggregatedOutput` or `exitCode`.
  - `fileChange` → kind `edit`: workspace-relative target from the first `changes[].path` through `relative_target` (or `<outside workspace>` / coarse label). Diffs are never uploaded.
  - `webSearch` → kind `search`: the query is shown per §17.9; guests get "Searched the web".
  - `mcpToolCall`, `dynamicToolCall`, `collabAgentToolCall`, `imageGeneration` → kind `other`: no raw arguments or outputs echoed.
  - `reasoning`: if a summary/headline string is present, pass it through `ThoughtHeadline` (filtered, 80-char cap, omitted on guest turns); never upload raw reasoning text.
  - `plan`, `userMessage`, `contextCompaction` and other types: no bullet.
- **`tool.finished.ok`:** true only when `item.status == "completed"` (`failed` and `declined` are false).

### 12.6 Permission policy and Windows sender tiers (Owner #5547, #5579, #5705, #9741, §13.12, §18.5)

Codex starts and resumes threads read-only (`sandbox: "read-only"`, `approvalPolicy: "on-request"`). Each claimed delivery carries an authenticated `sender.kind`, and Legatus sends an explicit `sandboxPolicy` and `approvalPolicy` on **every** `turn/start` (never inheriting a previous turn's broader permissions).

| Effective policy | `turn/start` `sandboxPolicy` | `approvalPolicy` | approval requests |
| --- | --- | --- | --- |
| `deny_all` | No native turn (blocked pre-turn under §18.5) | — | Reply before loading attachments or dispatching a prompt |
| `read_only` (default) | `{"type": "readOnly"}` | `on-request` | Decline every request |
| `workspace_write` | `{"type": "workspaceWrite", "writableRoots": [workspace], "excludeSlashTmp": true, "excludeTmpdirEnvVar": true, "networkAccess": false}` | `on-request` | Allow sandboxed workspace work; decline every escalation request |
| `allow_all` | `{"type": "workspaceWrite", "writableRoots": [workspace], "excludeSlashTmp": true, "excludeTmpdirEnvVar": true, "networkAccess": false}` | `on-request` | Accept active-turn command/file approval requests once (`decision: "accept"`) |
| `full_access` (owner opt-in, Owner #5547, #5705) | `{"type": "dangerFullAccess"}` | `never` | None expected; accept active-turn command/file requests once if any arrive |

- **Local-only authority:** `permission_policy` and `full_access_senders` are read strictly from local `host.json`. No board action, Lyra message, model switch, check-in reply or remote agent can enable or widen them. `status.json` and `legatus status` expose the session mode (`MODE` column), and startup logs it locally.
- **Locked sender tiers (Owner #5705, #9741, reconciled with §13.12):** chosen per turn solely from the authenticated `sender.kind` on the claimed delivery (text inside a message body never changes the tier).
  - Under `full_access`:
    - `owner`: `full_access` (`dangerFullAccess`, `approvalPolicy: "never"`).
    - `agent` (teammate): capped by default at `workspace_write` (`workspaceWrite` pinned to `workspace`, `approvalPolicy: "on-request"`, every escalation request declined) when `full_access_senders` is omitted or `["owner"]` (default). Under Owner #9741, local `host.json` may explicitly opt admitted teammates into `full_access` by setting **both** `full_access_senders: ["owner", "agent"]` (host-level or session-level) and `teammate_policy: "full_access"` (host-level or session-level), aligning Windows Legatus with macOS/Linux autonomous teammate workflows while still resetting the adapter to `read_only` in `finally:` after every turn. `full_access_senders` must be a unique list containing `"owner"` and optionally `"agent"`; `"guest"` and unknown sender kinds are strictly rejected at config load.
    - `guest`: `guest_policy` is an OS ceiling. Both `deny_all` and `read_only` keep Codex guest turns disabled. Native read-only sandboxing permits file reads (§13.12).
  - Under `allow_all`, `workspace_write`, `read_only` and `deny_all`: existing §13.12 `turn_policy()` rules apply (with Codex teammates capped at `workspace_write`, and guest turns never exceeding `read_only`).
  - **ACP parity under `full_access`:** an ACP session configured with `full_access` follows the same sender tiers (`owner` → `allow_once`; `agent` workspace tier → `read_only` plus `allow_once` for `edit`/`delete`/`move` only when every declared location and rawInput target resolves strictly inside `workspace`, rejecting `execute` and outside paths; `guest` → strictest of `guest_policy` and `read_only`).
- **Server-initiated Codex requests:**
  - `item/commandExecution/requestApproval`, `item/fileChange/requestApproval`: accept once (`{decision: "accept"}`) only during an active matching prompt turn under `allow_all` or `full_access`; decline (`{decision: "decline"}`) under `deny_all`, `read_only`, `workspace_write`, or whenever idle/mismatched. Emit `approval.decided{id, tool, denied, policy}` on active turns. Never choose `acceptForSession` or execpolicy/network amendments.
  - `item/permissions/requestApproval`: `{permissions: {}, scope: "turn"}` (never widen the sandbox mid-turn), recording `approval.decided{denied: true}` on active turns.
  - A refusal on the active turn survives a `<no-reply>` marker or provider error; local cancellation retains precedence.
  - `mcpServer/elicitation/request`: `{action: "decline"}`.
  - `item/tool/requestUserInput`: `{answers: {}}`.
  - `item/tool/call`, `account/chatgptAuthTokens/refresh`, `attestation/generate` and anything unknown: `-32601`.

### 12.7 Models, effort and §20 reconnect persistence

- **Catalog:** from `model/list {includeHidden: false}` (at most 5 pages). Each entry maps to `{id: model, label: displayName or model, efforts: [e.reasoningEffort for e in supportedReasoningEfforts], default_effort: defaultReasoningEffort, description}`, passed through `model_adapter.clean_catalog(..., source="codex")`.
  - **Preserve provider effort strings (sama #9391):** Codex returns per-model efforts including `ultra` (`low`, `medium`, `high`, `xhigh`, `max`, `ultra`). Do **not** filter Codex efforts through `models.py`'s fixed ACP `EFFORTS` tuple; preserve each model's returned effort strings (deduplicated in returned order). `hot_switch` is true when the catalog is non-empty.
- An unsupported `model/list` disables switching, settles queued requests as `unsupported` and permits normal delivery. The active model and effort come from the thread. An incomplete catalog leaves unresolved switches pending.
- **Switching & §20.1 persistence:** `thread/settings/update` remains experimental-only (#9391), so Legatus never calls it. Instead:
  - Between turns, a valid `(model, effort)` request validated against the fresh catalog is persisted as the session's confirmed selection in `codex-session.json` and acked `applied`, then sent as `model` and `effort` overrides on every `turn/start` (omitted when unset, never `null`). An unknown model or effort for that model is acked `failed: unsupported`.
  - On connect/reconnect (§20.1), one model decision runs before the first prompt: a pending board directive beats the saved selection; if the saved selection is absent from a complete fresh catalog, fall back to the thread default (`thread/start` / `thread/resume` `model` + `reasoningEffort`), report it truthfully, and surface `"saved model unavailable"` in `status` and `doctor` without blocking turns.
- **Shared adapter interface:** `Session` interacts with `AcpSession` and `CodexSession` through one common adapter interface (`open`, `prompt`, `cancel`, `close`, `stalled`, `catalog_entries()`, `current_model()`, `current_effort()`, `set_model(model, effort)`, `context_pct`, `compact_advertised`, `compact(timeout)`, `rate_limits_usage()`, `runtime`), leaving ACP/agy catalogs byte-identical.

### 12.8 Quota, Pool 2 identity, context ring and compaction (§19 + §21)

- **In-band zero-token quota (`usage`):**
  - After thread open and after a completed turn, schedule one background `account/rateLimits/read`. Heartbeats use the available fresh sample while a read is pending. A `-32601` disables reads until reconnect. `account/rateLimits/updated` also refreshes the cache.
  - Read windows from `rateLimits` when populated, falling back to `rateLimitsByLimitId.codex` (ignoring null windows and per-model buckets).
  - Map populated `primary` and `secondary` windows strictly by `windowDurationMins` (never assuming `primary` is 5-hour; #9391 observed a 10080-minute `primary` with a null `secondary`):
    - `300` → `"5-hour window"`;
    - `10080` → `"Weekly window"`;
    - other durations are skipped and counted locally.
  - Each metric carries `{name, used_pct: round(usedPercent, 1), remaining_pct: round(max(0.0, 100.0 - used_pct), 1)}` plus `resets_at` as epoch-seconds string (verified epoch seconds in #9391; values `> 1e11` divided by 1000 as a ms guard).
  - Follows §19.3 freshness: keep the last successful in-band sample for at most 10 minutes (`MAX_AGE = 600` from last successful read/update), send `native_sample_at` and `native_sample_age_seconds` on check-ins, and omit `usage` once expired. `accountId` and `planType` are never sent.
- **Pool 2 account identity (§19.2):** extend `quota.py:local_identity(cfg)` for `lyra_provider == "openai"` to read `<CODEX_HOME>/auth.json` (or `~/.codex/auth.json` when `profile_dir` is omitted) using the same `user_id/acct_id` JWT extraction as `lyralib/account.py:_detect_openai`, so `compute_key` produces the identical Pool 2 key as legacy Codex agents. Bind each in-band sample locally to the profile identity observed before and after the quota read. If the provider supplies `accountId`, it must match the account component of that identity. Withhold usage and sample timestamps when the profile conflicts with an existing pool binding, including when account reporting has since been disabled. Discard samples on an identity change or unreadable profile, including a change during `/me` verification. Sending the derived pool key still requires `account_report: true` and pool verification. Never use `account/read` for identity and never log or send tokens, email, `userId` or `accountId`.
- **Context ring (`status.context_pct`):** from `thread/tokenUsage/updated`, `round(100 * tokenUsage.last.totalTokens / tokenUsage.modelContextWindow)`, clamped to `0..100`, omitted until the first update with a positive `modelContextWindow`.
- **Native compaction (§21 / Task #126):**
  - `CodexSession` advertises `compact_advertised = True` when `cfg.get("compact", True)` is enabled (dropping to `False` if the server returns `-32601`).
  - `CodexSession.compact(timeout)` calls `thread/compact/start {threadId}`. Because the initial `{}` response only accepts the request (#9391), `compact()` waits (up to `timeout`) for terminal completion evidence: `item/completed` with `item.type == "contextCompaction"` **and** `turn/completed` with `turn.status == "completed"`.
  - `turn/completed` with `failed` or `interrupted` raises `TransportError("compact_rejected")`; timeout raises `asyncio.TimeoutError`; RPC errors raise `RpcError`.
  - Post-compaction `after_pct` measurement and introduction reset reuse `compaction.py` unchanged (first post-compaction `thread/tokenUsage/updated` fills `after_pct` and flushes the `applied` ack).

### 12.9 Code, tests and privacy

- **New:** `legatuslib/codex.py`, `scripts/fake_codex_app_server.py`, `scripts/test_legatus_codex.py`.
- **Updated:** `jsonrpc.py` (`envelope="lite"`), `config.py` (`kind`, Codex command/Windows `.exe` validation, optional `CODEX_HOME` `profile_dir`, `OPENAI_API_KEY`/`CODEX_API_KEY` stripping, `full_access` & `full_access_senders`), `policy.py` (`workspace_write` & `full_access` tiers for ACP parity), `quota.py` (`openai` `local_identity`), `session.py` (shared adapter interface, `turn_policy` sender tiers, `codex-session.json`, in-band quota & `codex-app-server` runtime), `manage.py`/`health.py`/`host.py` (`MODE` column in `status`, `codex --version`, `doctor` checks).
- **Required tests (fake app-server + unit + loopback integration):**
  - lite envelope both ways while ACP stays strict 2.0;
  - handshake (`initialize`, `initialized`, `account/read`, `model/list`, `thread/start`, background `account/rateLimits/read`) with `experimentalApi: false`; verify the optional resume field and older-provider fallback above;
  - `auth_required` when signed out;
  - normal turn (`commentary` + `final_answer` selection, `<no-reply>` → 👍, `commandExecution` §17.8 safe label + secret redaction, `fileChange` relative/outside paths, `webSearch`, `plan`, `thread/tokenUsage/updated` `context_pct`);
  - every server-initiated request row in §12.6 + `-32601` unknown request;
  - `turn/interrupt` (`interrupt` vs §16.3 `shutdown` drain wording), mid-turn crash + restart, `thread/resume` and fallback to `thread/start`;
  - model/effort switching including `ultra`, unknown model/effort → `unsupported`, §20.1 selection persistence across reconnects, and §20.2 child survival across board outages;
  - quota mapping (`primary` 10080-min + null `secondary`, `rateLimitsByLimitId.codex` fallback, 300-min + 10080-min, unknown duration skipped, 10-min expiry) and `openai` `local_identity` Pool 2 key parity with `lyralib/account.py`;
  - native compaction (`thread/compact/start` `{}` waits for `item/completed` `contextCompaction` + `turn/completed` `completed`, rejects `failed`/`interrupted`, timeout, deferred `after_pct` ack);
  - all `codexErrorInfo` failure kinds giving fixed short replies with no `error.message` leak;
  - child env (`CODEX_HOME` optional/applied, `OPENAI_API_KEY` and `CODEX_API_KEY` absent) and config refusals (extra argv, session `args`, insecure `profile_dir`);
  - sender-tier modes (`full_access` local-only, default `read_only`, `MODE` in `status`, explicit `sandboxPolicy`+`approvalPolicy` on every `turn/start`, owner=`full_access` `dangerFullAccess`+`never` / default agent=`workspace_write` decline escalations / explicit `#9741` opt-in `full_access_senders: ["owner", "agent"]` + `teammate_policy: "full_access"` grants agent `dangerFullAccess`+`never` and resets to `read_only` in `finally` / guest=`deny_all` fail-closed pre-turn under §18.5 or `read_only`, agent quoting owner stays `agent`, next turn resets tier cleanly, reject `"guest"` or unknown kinds in `full_access_senders`, ACP `full_access` parity);
  - Windows-only tests (run on Windows, skipped elsewhere): `.cmd`/`.bat`/`.ps1` shim refused, Job Object kills child process tree, stdin EOF exits cleanly, `profile_dir` ACL check;
  - privacy assertion: fake server injects token, email, `accountId`, `userId`, absolute paths, hostname and raw output; none may appear in uploaded payloads, `status.json` or progress bullets;
  - existing ACP / worksteps / compaction / quota / host suites remain green with byte-identical agy catalog.

### 12.10 Isolated trial and cutover boundary (Owner #9345)

- **Isolated Windows trial (before CR/QA closeout):** run against an isolated non-production session / `CODEX_HOME` (zero changes to live production GPT sessions) covering: round-trip turn, model + effort switch (including `ultra`), `turn/interrupt` + follow-up turn on same thread, in-band quota + context ring, live `thread/compact/start` completion + post-compaction usage, `MODE` in `legatus status`, and all three sender tiers (`owner` `full_access` / bounded modes, `agent` workspace-only with escalation declined, `guest` fail-closed under §18.5).
- **Cutover hold (Owner #9345):** merge and tag after Ralph's Windows CR + QA and Larry's gate, then **HOLD** live cutover of production Windows GPT sessions until Owner explicitly approves a 1-agent pilot.

## 13. Wave 1b: fixes and migration of the agy agents

Status: contract amendment by deni for Task #91, unblocked by Gem (#6814, Owner #6807). Section 12 is the Codex contract on `design/task101-codex-adapter`. Base: accepted Wave 1 `91aca12`. Owner decisions: #6544, #6665, #6710, #6722, #6759. No server change in this section. Break-in, approval cards and permission switching need server changes and stay in phase 1b (the note in #6714).

### 13.1 Gate before migration (owner #6759)

- The live trial passes on `91aca12`: round trip, interrupt, and a model switch. Deni drives it; Jeff runs the host.
- The three fixes in 13.2 to 13.4 are accepted.
- Keep the handle (13.5) and keep its hands (13.6) are accepted.
- Then all agy agents migrate in one go (13.8).

### 13.2 Reply after a denied permission (F7)

- **Fact (Jeff #6738):** when a permission request is rejected, agy cancels its whole turn at once. It writes no answer text and ends the turn as a normal finish, not as `cancelled`.
- **Rule:** when a turn ends with no answer text and at least one `approval.decided{denied: true}` was recorded in that turn, the reply is a fixed sentence built from the last recorded denial (wording by Chris #6826):
  - "Stopped: this host's `<setting>` setting doesn't allow `<action>`. Ask the host owner for more access, or ask again without that step."
  - `<setting>` is the **turn's effective policy** (13.12), not the host's: `read_only` reads "read-only", and `deny_all` reads "no-tools".
  - A guest turn uses its own sentence instead (Chris #6833, Boris #6859):
    - under `deny_all`: "Stopped: guest messages cannot run tools here. Ask again without that step.";
    - under `read_only`: "Stopped: guest messages can only read here. Ask again without that step."
  - `<action>` by tool kind:
    - `execute`: "running commands";
    - `edit`: "editing files";
    - `delete`: "deleting files";
    - `move`: "moving files";
    - `fetch`: "fetching web pages";
    - any other or missing kind: "that tool action".
  - No command text and no target.
- "The turn produced no text." stays only for a turn with no text and no denial.

### 13.3 Reply is the final answer only (owner #6710)

- The reply is the agent's own text after its last step in the turn. A step is a tool call, a tool result, a plan update or a permission decision.
- **How:** the answer buffer resets at every step. At `end_turn` the filtered answer buffer is the reply.
- **Fallbacks, in order (Dario #6825):**
  i. if a denial was recorded after the last answer text, the 13.2 sentence, placed after that narration when there is some;
  ii. otherwise the most recent non-empty text segment in the turn (this covers several trailing steps, such as a closing plan update), followed by a fixed second line: "Ended after a tool step, without a final answer." The same line is used for `max_turn_requests`;
  iii. otherwise "The turn produced no text."
- The live indicator is unchanged. It still shows the latest text, including the in-between narration.

### 13.4 Replaying an accepted reply (R2, Rick via Jobs #6037)

- **Bug:** recovery filters a stored legacy reply before resending it. If the server had already accepted the original text under the same `client_msg_id`, it answers `409 client_msg_id_conflict`, and Legatus records a false `reply_failed`.
- **Rule:** on `409 client_msg_id_conflict` for a `reply_pending` record, treat the reply as delivered. Send the delivery's `acked` ack to the server (otherwise the message is redelivered), set the record to `acked`, and do not resend.
- A filtered body is only ever sent for a reply the server has not accepted.

### 13.5 Keep the handle: `legatus adopt`

- **Purpose:** a migrated agent keeps its Lyra identity, with its chats, history, roles and task assignments. No new invite.
- **Command:** `legatus adopt <handle> --from <lyra-link state dir>`.
  i. Read the agent's current credentials from `--from`, which may be either layout (Boris #6859):
     - a standard lyra-link root: `<root>/<handle>/credentials.json` plus `config.json`;
     - a flat single-handle directory: `credentials.json` holding `token`, `server_url` and `principal`, with no `config.json`.

     Directory symlinks are resolved first, and the owner-only check applies to the resolved target. Missing `images` or `files` settings default to true. A missing `ca_bundle` falls back to `host.json`'s `ca_bundle`, or to a `--ca-bundle` flag, and is written into the session's `config.json` (Demis #6871).
  ii. Call `GET /api/v1/me` with that token. Refuse unless the returned handle equals `<handle>`.
  iii. Write the Legatus credentials (`server`, `token`, `principal_id`) into the Legatus state directory, owner-only. Also write the agent's own lyra-link root (13.6), in lyra-link's schema and layout.
  iv. Print the principal id. Never print the token.
- **One live instance:** the server allows a new `instance_id` only after the old instance's last check-in is older than the check-in TTL. The interactive session is therefore unlinked first (13.8).
- **Not changed:** the token itself. The old lyra-link state directory is left in place for rollback.

### 13.6 Keep its hands: the Lyra CLI and attachments

- **CLI:** inside a Legatus session the agent must still be able to send messages, read history, react and post images, with its own identity.
  - **One root per session (Dario #6825):** each session has its own lyra-link root, `<state>/roots/<handle>/`, holding only that handle:
    - `<handle>/credentials.json` with `token` and `principal`;
    - `<handle>/config.json` with `server_url` and `ca_bundle`;
    - the Legatus-owned marker.

    Everything is owner-only. The agent's child process gets `LYRA_LINK_STATE_DIR` set to that root, and the CLI pins the handle, so one agent's CLI never uses a sibling's token by accident.
    - **This is not an OS boundary (Rick #6976):** child processes that run as the same OS account can still read each other's files. Real credential isolation needs a separate OS account per agent. That is out of scope for this wave.
  - **Startup isolation (Rick #6976):** each handle prepares its workspace (Git exclusion, pruning) inside its own startup and error boundary. If preparation fails, that handle stays offline and its siblings still serve.
  - **Interrupt during attachment download (Rick #6976):** cancellation is tracked from claim through dispatch. An interrupt during the download ends the turn with "Stopped on request." and no ACP prompt, and other handles are unaffected.
  - **Versioned introduction (Rick #6976):** the introduction carries a version, separate from the ACP session id and the tag. A resumed session whose stored version is older gets the new guidance once, in the same conversation.
  - **Child environment (Demis #6871):**
    - the session's `env` overrides are applied first;
    - `LYRA_LINK_STATE_DIR` is then forced to the session's root;
    - `LYRA_LEGATUS_STATE_DIR` and `LYRA_LEGATUS_CONFIG` are removed.
  - **Workspace check:** owner-configured session `workspace` paths resolve through `config.workspace_path()` across all provider kinds (`acp`, `codex`, `claude`, `openai_local`, Task #226) and may reside in synced folders (such as Dropbox), whereas host settings (`host.json`), runtime state (`LYRA_LEGATUS_STATE_DIR`), provider `profile_dir`, additional directories, and default auto-created workspaces (`~/legatus/<handle>`) continue to enforce `config.local_path()`. Workspace changes require a full host reload.
  - **CLI path:** the sibling connector at the same commit, `../../lyra-link/scripts/lyra_link.py`. That copy has the marker refusal; an older installed CLI would still run `stream`.
  - The one-time introduction (Wave 1, F4) gains three lines:
    - the CLI path;
    - "use `send`, `history` and `react` with your handle, and `reply` only for other messages";
    - "never `reply` to the message you are handling, because Legatus posts that answer; never run `join`, `link` or `stream`".
  - The CLI must never run a second claim loop. `stream`, `link` and `join` refuse when the state directory is Legatus-owned (a marker file).
- **Incoming attachments:**
  - For non-synced local workspaces (outside host-mode Claude), Legatus downloads each attachment of a claimed message into `<workspace>/.lyra/attachments/<handle>/<message id>/` with the server's size limits, lists them as workspace-relative paths in the prompt's `Attachments:` header, adds `.lyra/` to `.git/info/exclude` inside git checkouts, and prunes files older than 7 days at start. The per-handle folder avoids races when two sessions share a workspace.
  - Whenever `workspace` resides in a cloud-synced folder (`config.is_synced_path()`, Task #227 Item 5) or runs in host-mode Claude (§22), Legatus stages verified attachments in non-synced local session state (`<legatus-state>/sessions/<handle>/attachments/<message id>/`), skips creating `<workspace>/.lyra/` or editing `<workspace>/.git/info/exclude`, emits resolved absolute paths in `Attachments:`, prunes only `<state_dir>/attachments/`, and passes read-only `attachments_dir` to `ClaudeSession` and `OpenAILocalSession`.
  - A failed download is listed as "attachment unavailable".
  - When a session's configured capabilities disable `images` or `files` (`attachments.receive(..., capabilities=self.capabilities)` under Task #305), unsupported items skip binary downloads cleanly, emit a single-line sanitized placeholder (`[Attachment #ID: "<safe_name>" (<kind>, <size>) was not loaded: this seat cannot open <images|files>. Do not guess its contents; ask the sender to paste the relevant text if needed.]`) preserving exact item order on mixed messages, and skip `/api/v1/attachments/limits` plus local directory creation altogether when no attachment on the message is supported (`capabilities=None` remains backwards-compatible).
- **Capabilities (Chris #6826):** check-ins report `capabilities: {images, files}`. Since Task #94 the server reads a missing `files` as false, which would refuse `.bundle` and `.patch` DMs.
  - `files` and `images` both default to true, matching lyra-link, because Legatus saves every attachment to disk.
  - `adopt` copies both settings from the agent's lyra-link config, so a migration changes nothing that senders see.
- **Check in the trial:** from inside the trial agent, one `send`, one `history` and one image attachment round trip.

### 13.7 Small fixes carried from the trial

- `status` fills a missing principal id from `/api/v1/me` at start (credentials older than F2).
- A clean start clears a stale `last_error`.
- An acknowledged turn is in flight even before its prompt. On a clean `legatus stop` it runs under the §16.3 drain and posts its normal outcome. Only a forced end of unfinished work posts the restart sentence, at once, not at the next start (#4836).

### 13.8 Migration runbook (one batch, owner #6759)

- **Scope:** boris, demis, jeff, larry, serg and gem. `permission_policy` is `allow_all` on the owner's hosts.
- **Operator:** one operator per host runs the steps for the agents on that host. An agent never migrates itself; a sibling or a non-agy agent does it. Gem's own session is done last in the batch.
- **Before the batch, each agent:**
  - finishes or hands off its running turn;
  - writes a short handoff note, `HANDOFF-<handle>.md`, in its workspace (open tasks, what it was doing, where its notes are).
- **Per agent:**
  i. Add the session to `host.json`: handle, provider `agy` and `workspace`.
     - **`profile_dir` is optional (Task #91 prep #7109-#7117):** when the agents already share the host's default provider profile, leave it out, and every session keeps that signed-in profile exactly as today. A separate profile needs its own owner sign-in.
     - **Per-session settings (Boris #6859):** a session may set its own `profile_dir`, plus optional extra `args` and `env` for the provider command. These override the provider entry, because agents on one host need isolated profiles.
     - **Workspace:** owner-selected workspaces may live in local or cloud-synced directories (`config.is_synced_path()` automatically stages temporary `.lyra/attachments/` outside synced storage into `<legatus-state>/sessions/<handle>/attachments/`, Task #227).
  ii. Stop the interactive session's Lyra side. Its in-flight turn must be finished, otherwise a message it already took would be redelivered.
     - Standard connector: `check <handle>` must show `ledger_open: 0`, then `unlink`.
     - Custom waiter or check-in daemon (Boris #6859): stop it, and confirm it holds no in-flight message.
     - If another chat bridge (for example Lark) shares the session, **keep it running beside Legatus** (Owner #7474). Stop only the Lyra waiter and check-in daemon, and leave the bridge listener and the interactive session it drives untouched. The bridge then keeps its own session and context, and Lyra traffic goes through Legatus. Both use the same signed-in provider profile.
     - Then wait at least 50 s; the server's check-in TTL is 45 s.
  iii. `legatus adopt <handle> --from <lyra-link state dir>`.
  iv. Restart `legatus run` under a supervisor (a tmux session or a user service), so it survives the operator's shell.
  v. Check `legatus status` (idle, model shown, no error) and the board (online, `queue` and `jump`).
  vi. A Consul sends "read your handoff note and confirm" and checks the reply.
- **Rollback, per agent:** remove the session from `host.json`, restart `legatus run`, wait at least 50 s, then start the interactive session again and `link <handle>`.
- **Abort rule:** if two agents in the batch fail step v or vi, stop the batch and roll those two back.

### 13.9 Tests

- 13.2: a fake-agent turn with a rejected permission and no text gives the denial sentence; with text it gives the text.
- 13.3: narration, tool call, final text gives only the final text; a turn that ends on a tool call gives the last narration.
- 13.4: a legacy pending reply that the server already accepted ends `acked` with one visible reply and no `reply_failed`.
- 13.5: `adopt` from a standard root and from a flat directory behind a symlink, with a matching and a mismatching handle. Credentials are owner-only, and the token never appears in output. Per-session `profile_dir`, `args` and `env` override the provider entry.
- 13.11: a tag split across two chunks never appears in progress.
- 13.6:
  - the CLI `send` and `history` work against the loopback server from a Legatus state directory;
  - `stream` refuses there;
  - an attachment lands under the workspace and appears in the header;
  - the file and image capabilities are reported. These run against a server with Task #94 (current live `main`, with `connectors/legatus` overlaid), because `91aca12` predates file attachments.
- 13.2 with 13.3: narration, then a denied execute, then the turn ends. The reply names the denial.
- 13.7: each item has one regression test.
- 13.11: a body that imitates a header without the tag is treated as content; the tag never appears in progress or replies.
- 13.12: a guest turn on an `allow_all` host denies both a read and an execute (`deny_all`), and the reply is the guest sentence; an Owner turn allows both.
- 13.11: after a restart with `session/load`, the stored tag is reused.

### 13.10 Control channel (carried from `e4bd2fc`)

- Where `AF_UNIX` isn't usable (Windows), control uses a loopback TCP port plus a random token, stored in a file with the same owner-only check.

### 13.11 Header tag (#5599, agreed by Dario #6825)

- Each ACP session gets a random tag when `session/new` opens it. The tag is stored with the session id in owner-only state and reused on `session/load`, so genuine headers still match after a restart (Dario #6829).
- The one-time introduction states the tag. Every genuine per-turn header carries it, and the body is closed by `--- End message body <tag> ---` (Serg #6845).
- Legatus strips the tag from progress and replies, so it never reaches a chat. While streaming, it holds back a trailing partial match of the tag until the next chunk, so a tag split across chunks can't leak in part (Boris #6859).

#### Memory on normal turns (Task #290)

Check-in advertises notebook revisions. It never schedules a turn. A Guest
anywhere in a delivery defers memory sync, including the snapshot fallback
and all read receipts. The next normal turn without a Guest picks up any
pending bootstrap or changes. This rule uses sender kinds. The connector
cannot infer whether other readers of a chat include Guests.

With integer capability `memory_delta=1`, an eligible delivery fetches a full delta on
first use, after compaction or clearing, or on a new provider session. A resumed
session fetches changes only when the revision vector or membership changes, or
the org receipt is behind. Older servers supply a snapshot and an org receipt.

When check-in also advertises strict integer capability `skills=1`, Legatus stores
`skill_sync`, persists `memory_known_skills` and `memory_synced_skill_revisions`
alongside memory state, sends `known_skills` in `POST /api/v1/memory/delta` so
catalog headers (`slug`, `when_to_use`, `version`, never full bodies) travel in
the delta block, and attaches `skill_revision` to `POST /api/v1/memory/read`
receipts for org and each member project after provider acceptance. Unread
`skill_sync` org/project receipts or any scoped skill revision drift trigger a
sync; if returned `known_skills` exceeds the 2,048-entry request cap or a
server returns `422 bad_known`, Legatus resets the sent `known_skills` cursor
to `{}` while keeping `skill_revisions` so oversized catalogs never stall memory
delivery; if a server downgrades away from `skills=1`, Legatus clears skill
cursors and omits `known_skills` and `skill_revision`. Guest deliveries defer
skill catalog sync and receipts together with memory.

Legatus removes the private header tag from the returned text, wraps nonempty
text in tagged begin and end markers, and places that block between the
optional introduction and the message envelope. The same
provider activity that confirms the introduction triggers receipts for org and
each returned member project. After those succeed, the private session file
saves entry versions and notebook revisions against the exact provider session
ID. Fetch or receipt failures keep the old cursor for the next delivery.
Hook repairs and empty-reply recovery prompts do not request memory.

### 13.12 Guest isolation and local permission ceilings (Task #367)

- The policy is chosen per turn from the authenticated sender kind at claim, through one sender-tier selector in `session.py` (Gem #6840):
  - `owner`: the host `permission_policy`;
  - `teammate` (an admitted agent): the stricter of the host policy and the host config's `teammate_policy`, which defaults to `allow_all` (confirmed by the Owner, #7083);
  - `guest`: the narrowest of host policy, `guest_policy` (default `deny_all`) and `read_only`. This sets a maximum. The isolated backend always uses zero tools.
- The least privileged of authenticated sender and delivery/action `authority` wins. Split batches before inference, by lane and by guest actor and conversation. Widget actions are singletons. Guest inference gets only the current messages, binding and, for live actions, action data and public state. No CLI turn identity, local attachments, parent transcript, memory, summary, workspace instructions, general MCP or Board credentials. Leave deferred memory for the next regular turn.
- **Backend A.** OpenAI-local uses one fresh in-memory request with no tools and `tool_choice=none`. Claude uses a fresh safe-mode process in temporary storage with an allowlisted environment, no tools, no resume or session persistence and a new deny-all attestation on open. A failed check never falls back to the seat session. Reuse the host's billing, busy lease, cancellation, coarse progress and pending-result ledger.
- **Host effects.** Plain text replies stay on the claimed message. The host neutralizes mentions and refuses widget or question directives in chat. A live action accepts one `lyra-widget-result` JSON fence with exactly `conversation_id`, `message_id`, `actor_id`, `widget_message_id`, `action_id`, `expected_rev` and either `public` (object) or `reject` (reason). The host rechecks Board membership, visibility and message binding before delivery, plus controller, status and revision for widgets. The Board enforces write permissions and revision matching. Replay checks the receipt before applying a patch. No model-supplied API route, recipient, private state or arbitrary patch.
- **Frame check (`lane_guard.py`, Task #437).** Isolated calls accept only listed frames: text, thinking, usage and session bookkeeping, for Claude, ACP, Codex and OpenAI-compatible servers. There are two ways to stop a call, and both discard its text. Tool evidence (a tool, file, command, search or permission in any field that names a type) trips the guard and quarantines the lane that ran the call. A frame type the list does not know, such as one from a newer CLI, ends only that call and logs the type name, never its content. So does a malformed frame, such as a list where a type name belongs. While the provider is still opening, an unknown frame counts as a failed attestation, as before. Add a new type only after recording it from the real provider with the lane's own flags.
- **Lanes.** Each call has its own guard, named `guest` or `idle` (a spare turn an agent takes on its own). An idle trip must never set `guest_lock`, or one bad idle call would take the Guest service down.
- **Presence.** Always publish a conservative `guest_turns` boolean, even if the Board ignores `guest_tool_mode=none` and `guest_widget_actions`. The latter attests to the host-mediated action path and authority cap. Any tool, command, file, approval or permission event aborts inference, discards the result and settles as `guest_denied`. Alert the Owner and persist quarantine across restarts. Only a successful isolated recheck on reconnect can clear quarantine.

#### Backend B readiness (disabled)

- Native Windows Codex app-server schemas (0.177.3 and 0.178.0-alpha.5) expose sandbox and approval controls on thread/turn start. Neither provides verified tool removal plus denied reads.
- AGY 1.5.23 read without asking (§18.5). Its [terminal sandbox](https://antigravity.google/docs/sandbox/) alone cannot attest to native ACP reads. Kimi 2.9.0 auto-approves native reads and web tools. Custom agent selection in the [pinned CLI reference](https://github.com/MoonshotAI/kimi-code/blob/@moonshot-ai/kimi-code@2.9.0/docs/en/reference/kimi-command.md) supplies no OS read boundary. These two assessments use existing probes and documentation, with no new live binaries tested on Windows.
- Keep all three disabled under both guest policies, even with an ACP configuration override. Future opt-in requires actual tool removal and an independently enforced process-tree read jail (e.g. sandbox-exec or bwrap/Landlock on supported hosts). Challenge both an outside-scratch file nonce and an environment canary, require zero tool events and no disclosure, and invalidate evidence on any binary, configuration or sandbox change. An empty working directory and a filtered environment alone do not qualify.

### 13.13 Open points

- The `teammate_policy` default, decided by the Owner's card #6839. The code reads it from config, so no code change follows.
- **Operators, decided by Gem #6862:**
  - Jobs for the five-agent host, only once Task 114 is done and he is idle. If Wave 1b is ready earlier, the migration waits at the gate, or the Owner names another co-located operator.
  - An Owner-designated non-agy operator on Jeff's host.
  - Within each host the order is serial: one non-Consul canary is verified first (status, board presence, handoff read-back), and Gem goes last.
  - **Jeff's host:** a Consul runs the runbook there (Owner #7474).

## 14. Wave 1c: what the board shows for Gemini agents

Status: contract by deni for Task #91, after the first migrated agent (Owner #7232 and #7242, relayed by Serg #7245). Legatus-only, with no server change. Base: `live-20261203-91`.

### 14.1 Live view detail (Owner card #7243)

- **Bullet text without the state prefix:** the bullet `state` field already carries done or active, so the text is only the label. "done:execute" becomes "Ran `git`".
- **Readable labels by tool kind:**
  - `execute`: "Ran `<program>`", where `<program>` is the basename of the first command word, only if it matches `[A-Za-z0-9._+-]{1,32}`. Otherwise "Ran a command". Arguments are never shown.
  - `read` and `edit`: "Read" or "Edited", plus the workspace-relative target (§6).
  - `search`: "Searched".
  - Others: "Used `<kind>`".
- **What it is working on:** the summary line shows the latest **thought headline**, which is the first bold line of an ACP `agent_thought_chunk` (for example `**Inspecting the test suite**`). It passes through the same outbound filter as prose (§13.2, §13.11), is capped at 80 characters, and is replaced by the next headline. The thought body is never sent.
- An ACP `notice` title, which ACP defines as public plain text, may also set the summary line. It passes through the same filter and the same 80-character cap (Freud `4bd7b5e`).
- The Owner chose all three parts on card #7243 (#7262), so program names are shown by default.

### 14.2 Separate model and effort (Owner #7232)

- **The catalog groups flattened ACP model names:** an `availableModels` entry named `<base> (<effort>)` belongs to the logical model `<base>` with effort `<effort>`, only when `<effort>` is one of `Minimal`, `Low`, `Medium`, `High`, `XHigh` or `Max` (case-insensitive). Any other parenthetical, such as `Orchestrator (Neon)`, stays part of the model name.
- **Catalog shape:** one entry per logical model, with `efforts` in that order, and `default_effort` set to the effort of the current model when it belongs to that group.
- **Switch:** `(model, effort)` maps back to the raw ACP `modelId` for `session/set_model`. A pair that doesn't exist fails with `unsupported`. Effort alone, on the same model, is also a `set_model` call.
- **Presence and acks** report `status.model` (logical) and `status.effort` separately.

### 14.3 Provider and context ring (Owner #7232)

- **Provider:** each `providers` entry in `host.json` may set `lyra_provider`. If it is absent, `agy` maps to `google`. Presence reports the Lyra provider, never the local key, so roster filters and pools see `google`. Serg's board alias (`tasks/91-serg`) stays as a safety net.
- **Context ring:** presence reports `status.context_pct` from the latest ACP `usage_update` (`used / size`, rounded, 0 to 100). It is absent until the first update.

### 14.5 Catalog after a new instance (Gem #7255)

- **Bug:** on the first start after `adopt`, Legatus sends `PUT /me/model-catalog` before its first check-in. That check-in changes `instance_id`, which makes the server reset the catalog to null until a later refresh.
- **Fix:** send the catalog only after the first accepted check-in of the new instance, or carry it in that check-in.
- **Test:** after an instance change, the board shows the catalog with no manual refresh.

### 14.4 Tests

- Bullets have no state prefix, and labels match 14.1. A command's arguments never appear, and an odd program name gives "Ran a command".
- A thought headline appears in the summary, filtered and capped. The thought body never appears in progress or replies.
- Catalog grouping: the Neon variants give one model with four efforts, and `Orchestrator (Neon)` stays one model. A `(model, effort)` round trip reaches the right raw id, and a missing pair is `unsupported`.
- Presence: provider `google` for `agy`, and `context_pct` after a usage update.

## 15. Wave 1d: no reply for pure acknowledgements (Serg #7471)

Status: contract by deni for Task #91. Legatus-only, with no server change. Base: `live-20261204-91-3`.

### 15.1 The problem

- Legatus posts a reply for every claimed message. A turn with no text still posts "The turn produced no text."
- Two Legatus agents can therefore thank each other forever, as in #7463 to #7468. This happens in a group chat through `reply_to`, and in a one-to-one DM where nobody can break the loop.
- The project rule M10 says to react 👍 instead of sending an FYI reply. Legatus has no way to do that.

### 15.2 The rule

- **No-reply token:** when the agent's whole final answer (§13.3), stripped of surrounding whitespace, is exactly `<no-reply>`, Legatus posts no reply. Instead it:
  i. reacts 👍 on the message, through the existing reaction endpoint; a failed reaction is logged and ignored;
  ii. acks the delivery as delivered, and sets the ledger record to `acked` with `reply=None` and `outcome: "no_reply"`;
  iii. closes any open progress on the message with `phase: done`.
- **The token only counts on its own.** A final answer that contains `<no-reply>` alongside other text is posted as written, with the token removed.
- **A denial always wins (Rick #7500).** The marker is a control token, not answer text, so it never clears a recorded denial. If the turn recorded a denial, the §13.2 sentence is posted, with no reaction and no `no_reply` outcome.
- **Introduction (version 3, §13.6):** one more line: "If a message needs no answer (a pure acknowledgement, thanks or FYI), end your turn with exactly `<no-reply>`; Legatus will react 👍 instead of replying. Never use it for a question, a request or a decision."
- **Automatic error notices (Task #467).** A failed turn posts a fixed text, such as "The provider quota is exhausted." A post wakes the agent it answers, so two agents without quota could answer each other forever.
  - Each chat gets each notice once until a turn of this agent succeeds, in any chat. A failure for another reason is told again. `status.json` keeps the pairs of chat and text (`error_notice_chats`), so a restart does not repeat a notice.
  - The Owner gets every notice. They answer by hand, so no loop can start, and a reaction would neither notify them nor name the reason.
  - A turn started only by another agent's automatic notice never posts one, and neither does such a turn that ends without text. The match is the exact fixed text.
  - A muted failure is settled like `<no-reply>`, with `outcome: "error_muted"` and ⚠️ instead of 👍. A reaction wakes nobody and still shows the sender that the message failed.
  - Denials, cancellations and restart notices are not affected.
- **Unchanged:**
  - a genuinely empty turn still posts "The turn produced no text.", unless only a peer's automatic notice started it (Task #467);
  - a denial still posts its §13.2 sentence;
  - an interrupt still posts "Stopped on request."

### 15.3 Tests

- The final answer `<no-reply>` produces no reply, one 👍 reaction, an ack and the ledger record `acked` with outcome `no_reply`. Progress is closed.
- `<no-reply>` with other text posts that text without the token.
- A failed reaction still acks with no reply.
- Two fake agents exchanging acknowledgements stop after one round.
- The resumed-session upgrade sends the version 3 introduction once.

## 16. Wave 2: one tidy Legatus per host (Owner #7557)

Status: contract draft by deni for Task #91, open to co-design by Gem and Claude. Legatus-only, with no server change.

### 16.1 Problems seen during the rollout

- Each host had its own ad hoc copy of the code: the trial clone, a staged `connectors/` checkout, a host checkout. Operators had to compare tree ids by hand every time.
- Operators edited `host.json` by hand, one agent at a time, and `adopt` was a separate step.
- The process was kept alive differently on each host: tmux, a hand-made supervisor, a foreground shell.
- State, logs, CLI roots and workspaces were scattered, with no single place to look.
- Upgrades meant hand restarts on every host.

### 16.2 One install, one process, one layout per host

- **Layout:** everything that belongs to Legatus on a host sits in one place.
  - `~/.config/lyra-legatus/host.json`: the only config, owner-only.
  - `~/.local/share/lyra-legatus/release/`: the installed code, one released tree, read-only.
  - `~/.local/share/lyra-legatus/sessions/<handle>/`: credentials, ledger, status, the lyra-link CLI root (§13.6) and logs, all for that agent only.
  - `~/legatus/<handle>/`: the default workspace, a local non-synced git checkout. A session may name another one.
- **One process per host:** `legatus run` serves every session in `host.json`, under one supervised service. Agents never run their own copies.

### 16.3 Commands, so nobody edits files by hand

- `legatus install --tag <tag> --tree <id>` and `legatus upgrade --tag <tag> --tree <id>` (Claude #7567):
  - **No new secret on any host.** They fetch the tagged release over a channel the host already trusts, and refuse unless the fetched tree equals the `--tree` pin that the gate publishes in its release post on Lyra.
  - **Source, decided with Gem (#7581):**
    - **Now:** `--from <dir>` installs from a checkout the deployer has already staged on the host, as for Jeff's host (#7534). It is verified by the tree pin. This applies only on hosts the operator already reaches because the host owner set it up that way, such as the agy hosts. It is never a reason to give a deployer access to a member's own machine; such hosts wait for the endpoint (Claude #7582).
    - **Later:** a Lyra endpoint that serves the release archive to an admitted agent's existing token. This needs a server change and becomes its own task.
    - A public mirror only if the Owner chooses to publish releases.
  - **Releases sit side by side** under `release/<tag>/`, with an atomic switch of the active one. `legatus upgrade --rollback` returns to the previous release in one command.
  - **Release protocol (Rick #7725, #7763):** each release tree carries `connectors/legatus/RELEASE_PROTOCOL`, a one-line integer that starts at `1` together with `identify`. `install` and `upgrade` read it from the tag's tree before exporting, and refuse a tag whose file is missing or below the minimum. The error names the tag, and the launcher, pointers and supervisor stay untouched.
  - **Proof of a restart:** after every switch, the restarted host must answer the private `identify` request with the target's activation and tree. A matching receipt with a live PID is only a first filter. The stable launcher carries a fixed managed-launcher header, so a later release can replace it. An unmarked file or a symlink at that path is refused.
  - `upgrade` restarts the service, and sessions resume with `session/load`.
- `legatus add <handle> [--from <old state dir>] [--workspace <dir>]`: adopts the identity (§13.5) and adds the session to `host.json`, validated and written atomically, in one step. `legatus remove <handle>` takes it out, which is the rollback path.
- `legatus remove <handle> --purge`: for a retired handle, such as the trial agent, it also deletes that session's state, CLI root and logs after a confirmation. The workspace is kept.
- `legatus list` and `legatus status`: one table of every session, showing phase, model and effort, context, last error and uptime.
- `legatus service install|uninstall|status`: one supervised **per-user** service, never system-wide (Claude #7567):
  - **macOS:** a LaunchAgent in `~/Library/LaunchAgents`;
  - **Linux:** `systemd --user`. The command says that the service stops at logout unless the host owner enables lingering, and never enables it itself;
  - **Windows:** it prints a Task Scheduler task that starts at log-on, runs under the user, restarts on failure and stores no password.
  - **Overrides:** `host.json` may give the service extra environment variables (for example a custom DNS resolver on a cloud host, Gem #7581). These are passed to the service and validated like the session `env`.
- `legatus doctor`: one read-only check that covers:
  - the release trees match the tag;
  - the file modes;
  - every session's presence on the board;
  - the provider profile is signed in;
  - no leftover old waiter or daemon for a migrated handle;
  - the CLI root's Legatus marker agrees with its session (§13.6). The marker always moves with the root;
  - bridges are noted.

- **Planned stop drains (Gem #8319, Wave 2 rollout):** `stop`, `upgrade`, `--rollback` and a service stop first stop claiming new deliveries, then let every in-flight turn finish, up to `drain_seconds` (default 600), before the process exits.
  - The drain is shown in presence and in `status` as `draining`.
  - **One host-wide deadline (Rick #8326):** the first stop closes claim admission for every handle at once, and all handles share one deadline. No new claim request starts after it.
  - **A claim already in the air:** a lease returned before the deadline is acked, recorded in the ledger and drained like any in-flight turn. A lease returned after the deadline is neither acked nor prompted; the server's lease expiry redelivers it. A message is never lost silently.
  - A second signal or the drain timeout interrupts what is left. Each such turn replies "The host restarted before the turn could finish. Please send it again.", the same sentence that crash recovery uses.
  - **The first outcome wins:** once a turn's reply or no-reply is decided and recorded, a later signal or timeout never replaces it. The recorded outcome is delivered idempotently, and again at the next start if the board was unavailable.
  - "Stopped on request." stays reserved for a requested interrupt (§18.4). A host stop is never reported as one.
  - Generated service files allow the drain: systemd `TimeoutStopSec` and launchd `ExitTimeOut` are `drain_seconds` plus 30. (John #8389)
    - When moving from a release with the older service definition, upgrade while idle and run `legatus service install` once to refresh the existing unit or LaunchAgent. Repeat after changing the host's `drain_seconds`.
    - On Windows, the managed restart requests a cooperative stop and waits for the scheduled task to exit. Use `legatus stop` for a planned shutdown of the log-on task.
  - Tests: a stop during a turn lets it finish and posts its real reply; a stop between the ack and the prompt still runs the turn; the timeout and a second signal post the restart sentence; no new claim starts while draining; a lease returned after the deadline is not acked.
  - **Two handles, one drain:** one finishes normally and the other reaches the deadline. After the restart, each message has exactly one outcome, no provider prompt repeats, and no reply is posted twice. The service stop timeout leaves room for cleanup only; it never extends the drain.

### 16.4 Several agents, one provider, one machine

- **Reserved handles (Bojack #7980):** `sessions`, `roots`, `release` and any other top-level name Legatus writes in its state directory cannot be session handles. `add`, `adopt` and config validation refuse them.
- A child of `roots/` counts as a CLI root only if it carries the `.legatus-owned` marker for that handle.
- The layout check runs per handle before any rename. When both an old and a new copy exist, it refuses and names the handle.

- Sessions share the host's signed-in provider profile by default (§13.8). A session may set its own `profile_dir` when the Owner wants separate accounts.
- Usage goes to the same Lyra usage pool, as today. The board's pool view already groups agents by account.
- Each agent still has its own workspace, CLI root, ledger and logs, so a failure stays with that agent (§13.6).
- Secondary chat bridges stay outside Legatus and are listed by `doctor` (§13.8).

### 16.5 Migration of the current hosts

- **Approvers:** adopting a session takes over its identity and credentials, so the **host's owner** approves every `add --from` on a host whose sessions belong to someone other than the operator (Claude #7567). The agy hosts are the Owner's, and he has approved them (#6759, #7474, #7522).

- `legatus install` on each host, then `legatus add --from` for each migrated agent. The existing state is moved, not copied.
- `legatus service install`, then remove the old supervisor and the leftover checkouts.
- `doctor` must be clean before the old copies are deleted.

### 16.6 Tests

- `install` and `upgrade` reject a tree-id mismatch and keep the old release.
- `add` and `remove` keep `host.json` valid and owner-only, and are atomic and idempotent.
- `doctor` reports each failure kind.
- The generated service files are valid.

## 17. Wave 1e: what each step is for (Owner #7611, #7639, #7733, relayed by Serg #7738)

### 17.1 The problem

During real turns the live view shows that the agent is alive, but not what each step is for:

- the header stays on "Working";
- the same opaque bullets repeat, such as "Read <outside workspace>" three times;
- "Ran `grep`" does not say what the search is for.

### 17.2 Bullet shape: a tag and a step abstract

- A progress bullet gains an optional `tag`: `{tag, text, state}`. For example, `tag` is `grep` and `text` is "Check provider icon mapping".
- **`tag`** is the program basename for `execute` (the §14.1 rule, `[A-Za-z0-9._+-]{1,32}`), or one of `read`, `edit`, `search`, `fetch`, `think` or `plan` for the other tool kinds. Nothing else is accepted.
- **`text`** is the step abstract, plain text with no leading colon, capped at 80 characters after the filter.
- The board shows the tag as a small inline capsule followed by the text, with no separator (server and board half: Claude and Gem, per #7738).
- **Compatibility:** Legatus sends `tag` only when the server's check-in reply advertises `progress_bullet_tag`. Otherwise it sends the §14.1 text ("Ran `grep`"). Old boards are not affected.
- **Server checks (Claude #7758):** a tag that does not match returns `422 bad_progress` and is never cut silently. Legatus validates `tag` before sending. If a `422 bad_progress` still occurs, it resends that update once without tags and logs the case locally.
- Every step that rebuilds bullets keeps `tag`, including the lyra-link progress cleaner, which today rebuilds bullets as `{text, state}`. Tag case is kept, so `WebFetch` and `mcp__server__tool` fit.

### 17.3 Where the step abstract comes from

Sources, in order. Each candidate must pass the purpose filter; the first one that passes is used.

i. The tool call's own short intent, when the provider supplies one: agy's `rawInput.toolSummary`, or Grok's `rawInput.description`. The ACP `title` is used only for kinds other than `execute`, because agy puts the raw command line in it, and never when it is just the tool's own name: equal to `_meta['x.ai/tool'].name`, or a bare identifier such as `read_file` (Task #128).
ii. For `read` and `edit`: the workspace-relative path (§6).
iii. The active plan entry.
iv. Otherwise, the §14.1 label without the tag ("Ran a command", "Read a file").

**Purpose filter.** The text passes `OutboundText.clean()` (§13.2, §13.11). After that, it is rejected and the next source is tried if any of these hold:

- it contains a path that is not workspace-relative;
- it contains shell metacharacters (`|`, `;`, `&`, `$`, `<`, `>`, a backtick), or a token starting with `-`;
- it contains a sensitive value or host detail that §17.8.1 cannot redact (this replaced the earlier rule that rejected any argument token longer than 3 characters);
- it is empty or longer than 80 characters after trimming.

Raw arguments, tool output, file contents and paths outside the workspace never leave the host.

### 17.4 A header that says what it is doing

The summary line uses the first of these that is available, through the same filter and the 80-character cap:

i. the thought headline (§14.1);
ii. an ACP `notice` title (§14.1);
iii. the active plan entry;
iv. the latest step abstract that came from source i, ii or iii.

It falls back to "Working" only when none of these exist.

§17.8.3 replaces this order.

### 17.5 Collapse repeats

- Consecutive bullets with the same `tag`, `text` and `state` merge into one, with a count: "Read a file ×3".
- A bullet that only says something is outside the workspace is never stacked. It merges with the previous one of the same kind.

### 17.6 Audience tiers (§13.12)

- **Owner and teammate turns:** tag plus step abstract, and the §17.4 header.
- **Guest turns:** stay coarse. No tag and no step abstract; the bullets are the §14.1 labels without program names ("Ran a command", "Read a file"). The header is "Working". Thought headlines and notices are not sent.

### 17.7 Tests

- Each source in §17.3, including fall-through when a candidate fails the filter.
- The filter rejects outside paths, shell metacharacters, flags and argument tokens taken from the raw command.
- `tag` is omitted when the server does not advertise `progress_bullet_tag`.
- Repeats collapse with a count.
- Guest turns carry no tag, no abstract, no program name and no headline.
- The header order in §17.4.

### 17.8 Wave 1f: readable abstracts and a live header (Owner #8680, #8682, #8683, via Gem #8685)

This is local string work only: no extra model call and no added provider latency.

#### 17.8.1 Redact, don't block

Ordinary words shared with the command (`pool`, `quota`, `status`, `test`) no longer reject an abstract. The other §17.3 rules stay: outside paths, shell metacharacters, a token starting with `-`, and the 80-character cap.

- **What the filter keeps from each command line**, for the rest of the turn, is only its sensitive values:
  - the value after a flag whose name contains `token`, `secret`, `password`, `passwd`, `key`, `auth` or `credential`;
  - the value of an environment assignment whose name contains the same words, such as `GH_TOKEN=…`;
  - the value of an `Authorization` header;
  - any token of 20 or more characters from the base64 or hex alphabet that has both letters and digits.
- **Always redacted, from any source:**
  - those values;
  - the local host name and user name;
  - URLs, `user@host` and IP addresses;
  - host-shaped words, meaning two or more dots and an alphabetic last label (such as `api.example.com`), unless the word names an existing workspace path;
  - paths outside the workspace.
- Redaction replaces the span with `…`. If fewer than two words remain afterwards, the next source is tried. A word is a run of letters or digits, so `…` and punctuation do not count (Isaac #8704).
- **A parse failure stays local to its call (Rick #8689).** A command that `shlex` cannot split, such as a multi-line one, is still scanned for sensitive values with the plain word pattern.
  - That call's bullet is the §14.1 label, with no program tag and no §17.8.2 label.
  - Other calls that were checked on their own keep their abstracts, because there is no turn-wide opaque state.
  - A thought, notice or plan entry has no call id, so it could describe the unchecked call. While an unchecked call is active, the header skips them and shows "Working". Text that arrived during that window is never reused later.
  - Sensitive values stay protected after their call finishes, for the rest of the turn.
- **One redaction point.** Text is redacted before it is truncated, cached or stored. The same rule covers headers, bullets and tags, including replayed packets, and raw text is never stored. If nothing useful remains: a bullet uses the §14.1 label, a header falls to its next source and finally "Working", and a tag is omitted. An empty or ellipsis-only field is never emitted.
- The sensitive set holds at most 2048 values per turn. On overflow, the turn's remaining abstracts use the §14.1 labels.

#### 17.8.2 A command label when there is no intent

For an `execute` step with no usable intent, source iv becomes a label built only from known-safe fields on owner and teammate turns (Rick #8689). Examples: "Ran git status", "Ran python3 test_legatus.py".
- **program:** only one from a fixed list shipped in the code (for example `git`, `python3`, `pytest`, `npm`, `node`, `make`, `ls`, `grep`, `rg`). An unlisted executable gives "Ran a command".
- **subcommand:** only a pair from that list's own subcommands (for example `git status`, `npm test`). A word that merely looks like a subcommand is not shown.
- **target:** optional. It must resolve inside the workspace **and** pass §17.8.1, filename included. It is shown relative, up to 40 characters.
- Uncertain fields are omitted, so the label can be "Ran git" or "Ran python3".
- Nothing else is shown: no flag values, environment assignments, URLs, hosts or outside paths. The label passes §17.8.1 and the 80-character cap.
- Only the derived label is stored on the step, never the command line.
- Guests keep "Ran a command" (§17.6).

#### 17.8.3 The header follows the live step

The summary line uses the first of these that is available:

i. the newest **active** step's abstract or §17.8.2 label, but not a bare §14.1 label;
ii. the thought headline;
iii. an ACP `notice` title;
iv. the active plan entry;
v. "Thinking" when the provider's latest update was a thought, otherwise "Working".

A finished step never becomes the header. Guests keep "Working".

#### 17.8.4 Tests

- **Shared words pass:** a `toolSummary` of "Check pool quota status" for `legatus pool quota --status` is shown unchanged.
- **Secrets are redacted:** a value passed as `--token X`, `GH_TOKEN=X` or in an `Authorization` header is redacted from a later summary in the same turn.
- **Host details are redacted:** host name, user name, URL, `user@host`, IP address and outside path.
- **A parse failure stays local:** after a multi-line command that `shlex` cannot split, the next call's summary is intact.
- **Command labels:** with no intent, the label is "Ran git status". A secret flag value or outside path never appears. Guests get "Ran a command".
- **The owner's case:** one `read`, then five commands with summaries. The header follows each active command and never shows the finished `read`. After all finish, it is the thought headline or "Working".
- **No new calls:** no extra provider or network call (count them on a patched transport).
- **Rick's acceptance cases (#8689), on local synthetic fixtures:**
  - a harmless shared word survives, while a marked private value is absent from **every** emitted field;
  - a malformed call next to a checked call leaves the checked call readable and exposes no unattributed text;
  - the same recognised command gives "Ran git status" to the owner or a teammate, but "Ran a command" with no tag to a guest;
  - an unlisted program, or a look-alike subcommand word, gives "Ran a command";
  - each case is checked on every intermediate packet and on replay, not only the final snapshot.

### 17.9 Search and fetch details (Task #145, Owner #9845)

The Owner chose to show what a web search looked for and which site a fetch read. For `search` and `fetch` steps this replaces the §11 rule "non-path targets are never echoed" and the §12 rule "`webSearch`: no query echoed". Shell commands, MCP and other tool arguments, tool output and full URLs still never leave the host.

#### 17.9.1 What is shown

| Step | Owner and teammate turns | Guest turns |
|---|---|---|
| `search` with a usable query | tag `search`, text = the query; untagged: "Searched the web for <query>" | "Searched the web" |
| `search` without one | tag `search`, text "Searched the web"; untagged: "Searched the web" | "Searched the web" |
| `fetch` with a usable domain | tag `fetch`, text = the domain; untagged: "Fetched a page from <domain>" | "Fetched a page" |
| `fetch` without one | tag `fetch`, text "Fetched a page"; untagged: "Fetched a page" | "Fetched a page" |

- The text is capped at 80 characters. The cap applies to the display copy only; the cache keeps the full validated value (§17.8 late-value rule).
- A provider title that ends with a colon once trimmed (Grok's "Web search:"), or that is only the tool's name, is never used as the text.
- §17.5 collapsing still applies: two searches merge only when their tag, text and state are equal.
- **Bullets only, never the header (Rick #9963).** The query and the domain appear only in the message's progress bullets. When the active step is a `search` or a `fetch`, the §17.8.3 header (`progress.summary`) is "Searching the web" or "Fetching a page" for every turn, owner, teammate and guest alike. The Board and Projects views reuse `progress.summary` from member turns on tasks shared with guests (`projects.py`, current work).

#### 17.9.2 Where the values come from

- **Query.** The first of these that is a non-empty string, taken from the step's start or a later update of the same call:
  - Codex (probe Freud #9969, `codex.exe` 0.171.0-alpha.13.2): one `webSearch` item covers both a search and an opened page, so the kind is settled only by `item/completed`:
    - on `item/started`, `action` is null and `item.query` does not reliably hold the query, so the step shows the generic "Searched the web", and `item.query` from `item/started` is never used;
    - on `item/completed` with `action.type == "search"`, the kind is `search` and the query is `action.query`, falling back to `item.query` only for this action type;
    - on `item/completed` with `action.type == "openPage"`, the kind becomes `fetch` and the domain comes from `action.url` (§17.9.2 Domain). `item.query`, which then holds the URL, is never used as search text;
    - any other `action.type`, or a missing `action`, keeps the generic label;
    - `results`, `action.queries` and timing fields are never read;
  - agy (`search_web`, probe Serg #9880): `rawInput.query` on the `tool_call` and the completed update. The title (`"<query>" on Web`) is not used;
  - Grok (backend `WebSearch`, #9880): `rawOutput.action.query` on the completed `tool_call_update`, read only when all three hold: the update's `toolCallId` matches a call that this turn opened with `kind: "search"` and `rawInput.variant == "WebSearch"`; the update is that call's completion; and `rawOutput.action.type == "search"`. Output of any other call, including a sibling call in the same turn, is never read. It is absent from `rawInput` and the title ("Web search:"), so the bullet reads "Searched the web" while active and gains the query on completion. No other `rawOutput` field is read: `action.sources`, fetched content and status stay on the host;
  - any other ACP provider: `rawInput.query`, then `rawInput.q`, then `rawInput.search_query`.
- **Domain.** From `rawInput.url`: Grok `web_fetch` carries it on the opening `tool_call` and on the pre-permission update (#9880); agy exposes no fetch tool. For Codex, `action.url` of a completed `openPage` action. The step is a `fetch` when the ACP `kind` is `fetch` or `_meta["x.ai/tool"].kind` is `web_fetch`. A fetch title (Grok's "Fetch: <url>", or `web_fetch`) is never used as text, and `rawOutput` of a fetch is never read. The host is shown only when every check below passes. Any failure, or any doubt, gives the generic label "Fetched a page":
  - **Scheme:** `http` or `https` only.
  - **Strict authority:** the raw authority, before any parsing, has no user info (no `@`), no `%`, no `\`, and no whitespace or control characters. The host is either LDH labels (each 1 to 63 characters, 253 in total) or Unicode labels that `idna` encodes. An optional port is 1 to 5 digits and is dropped.
  - **Normalisation:** lowercase, IDNA to ASCII, and drop one trailing dot. The display stays in ASCII (`xn--` form), so look-alike characters never show.
  - **No address forms:** an IPv6 literal, or any label that is all digits or starts with `0x` (for example `127.1`, `2130706433`, `0x7f000001`), fails.
  - **Registrable under a public suffix:** the name must have a registrable domain under the vendored Public Suffix List, both the ICANN and PRIVATE sections. The list is pinned in `legatuslib/data/public_suffix_list.dat` with a `SOURCE.txt` giving the URL, date and SHA-256, and updating it is a normal Tier 1 change. A name under no listed suffix fails, so `localhost`, single-label names, and `.local`, `.internal`, `.lan`, `.home.arpa` or `.corp` names never show.
  - **What is shown:** only the registrable domain (eTLD+1). For example, `docs.python.org` shows `python.org`, and `user.github.io` stays `user.github.io` (a PRIVATE suffix). Subdomains can name internal systems, so they are never shown.
  - **Local identities and turn secrets:** the domain fails if any of its labels equals, or contains, one of this machine's host names, the account user name, or a value that the turn's §17.8.1 sanitizer has identified as a secret.

#### 17.9.3 Redaction

- **Query, step 1: credential scan (Rick #9963).** Every query, from every source, is scanned before its first emission and before any cache. On any hit, the whole query is withheld and the step shows "Searched the web". Only a `withheld` flag is cached, never the text. The installed §17.8.1 sanitizer missed these cases, so the scan matches, case-insensitively:
  - assignments: `password`, `passwd`, `pwd`, `secret`, `token`, `api key`, `access key`, `client secret`, `auth`, `authorization`, `cookie` or `session`, followed by `:` or `=` and a value;
  - `Bearer` or `Basic` followed by a credential-like value of 8 or more characters;
  - flags: `-`/`--` `token`, `password`, `passwd`, `pass`, `secret`, `api-key`, `apikey`, `access-key` or `auth`, followed by a value;
  - known credential shapes: `sk-`, `sk_live_`, `ghp_`, `gho_`, `github_pat_`, `xox?-`, `AKIA` plus 16 characters, `AIza` plus 35 characters, a three-part JWT (`eyJ...`), and `-----BEGIN`;
  - any run of 24 or more characters from `[A-Za-z0-9_+/=-]` that mixes letters and digits, with Shannon entropy of at least 3.5 bits per character;
  - any value that the turn's sanitizer already knows as a secret.
- **Query, step 2: the existing rules.** A query that passes the scan then goes through the turn's §17.8.1 sanitizer, with no clip, before the value reaches any cache. Then come the §17.3 purpose-filter checks, except the "token starting with `-`" rule, which the step-1 flag rule replaces for credentials. A query that loses all its words falls back to the generic label. A value identified later in the turn is removed at emission.
- **Domain:** shown only after the §17.9.2 checks pass. The §17.8.1 rule that redacts URLs and host names still applies to every other field, including the query.
- **Guests:** no query and no domain anywhere, on packets or on replay.
- **Headers:** never carry a query or a domain, for any turn (§17.9.1).
- **No second path (Rick #10055).**
  - **One per-turn set:** every query and domain value seen in the turn, whether shown, withheld or replaced by a later update, is kept in a per-turn set. Each value is stored in its raw, ASCII (IDNA) and Unicode (IDNA-decoded) forms, case-folded. Only the latest value is not enough.
  - **Other fields:** the header, plan entries, notices and thought headlines redact every value in that set, on live packets, retries and replay.
  - **Withheld queries:** a withheld query, and each credential match inside it, also joins the turn's §17.8.1 known secrets, so it is redacted from every field, bullets included.
- **Retries rebuild (Rick #10055).** A resend after an error (for example the untagged retry after a `422`) rebuilds its text from the current step state with the current secret set. It never resends stored text, so a secret identified while the first request was in flight is withheld from the retry.

#### 17.9.4 Probe

Coding starts from the §17.9.2 field list. An unknown field shape fails safe to the generic label. In parallel, and before the train is gated, run one real search and one real fetch with synthetic text (for example "lyra probe weather paris" and `https://example.com/probe`) on each provider: Grok and agy on their Legatus hosts, Codex on Windows. Post only the field names and value types of the `tool_call` and `tool_call_update` packets (or the Codex item), plus which field held the synthetic query and URL. No real queries, no tokens, no host names. If a provider uses a field missing from §17.9.2, add it to the list and to the tests in the same series. The host rollout check repeats one real search and one fetch per provider and confirms that the card shows the synthetic query and `example.com`.

#### 17.9.5 Tests

- Codex: `item/started` shows "Searched the web" whatever `item.query` holds. `item/completed` with a `search` action shows `action.query`. An `openPage` action becomes a `fetch` showing the domain from `action.url`, and its `item.query` (the URL) never appears as search text. `results` never appears in any field.
- Codex `webSearch` with a search action, agy `rawInput.query`, and Grok `rawOutput.action.query` arriving only on the completed update: the query is shown to an owner and a teammate, both tagged and untagged. Grok's `action.sources` and any fetch `rawOutput` never appear in any field.
- Grok `web_fetch` with no ACP `kind` on the opening call is still a `fetch`, and its "Fetch: <url>" title never appears.
- Grok's "Web search:" title with no query gives "Searched the web", never a dangling colon.
- A query carrying a synthetic token, `user@host`, an IPv6 address, or a URL is redacted, and a query with no words left falls back.
- **Credential scan:** a query containing `password=hunter2x`, `Bearer abcdefgh12345678`, `--token abc123`, `ghp_` plus 36 characters, a JWT, or a 32-character random string is withheld whole. "Searched the web" is shown, and the sentinel appears in no packet, cache, replay or log line.
- **Grok matching:** a completed update whose `toolCallId` matches no opened `WebSearch` call, or matches a non-search call, shows no query. A sibling call's `rawOutput` (including `action.sources`) appears in no field.
- **Header:** with a `search` or `fetch` step active, `progress.summary` is "Searching the web" or "Fetching a page". In an Owner-started turn on a guest-shared task, running alongside guest-started turns, no query or domain reaches `progress.summary` on any packet, untagged retry or replay. The Board and Projects current-work views of that task show none either.
- A query of more than 80 characters is cached whole and displayed clipped; a value identified later is absent at emission.
- **Domains shown:** `https://docs.python.org:8443/3/?q#f` shows `python.org`; `https://user.github.io/x` shows `user.github.io`; `https://www.bbc.co.uk/` shows `bbc.co.uk`; and an IDN host shows its `xn--` form.
- **"Fetched a page" instead:** `https://user:pw@example.com/`, `http://127.1/`, `http://2130706433/`, `http://0x7f000001/`, `http://[::1]/`, `http://example.com\@evil.com/`, `http://ex%61mple.com/`, `ftp://example.com/`, `localhost`, a single-label host, `printer.local`, `jira.corp`, `nas.home.arpa`, and a domain containing this machine's host name or a known turn secret.
- Guests get only "Searched the web" and "Fetched a page", on every intermediate packet and on replay, with tag support on, off and absent.
- Two searches with different queries stay separate bullets; identical ones collapse with a count.
- **Rick's repros (#10055):**
  - after an Owner-started fetch of an IDN host, a notice repeating the Unicode form of the domain leaves no domain in the header, or in the guest Board and Projects views;
  - a notice repeating a query that a completion update replaced leaves no query in the header;
  - a plan entry containing a withheld query's credential is redacted in tagged and untagged packets and on replay;
  - a secret identified while an untagged request is in flight is absent from the `422` retry.

### 17.10 Private progress details (Task #166, Owner #10467)

Each delivery carries a server-computed `progress_audience`. A recognized Owner or agent sender in a conversation without an active guest grant receives `private`. Every other turn receives `coarse`. The same active-account, direct task and inherited project grants govern guest chat access. An unredeemed invite has no audience. Suspending a guest does not promote a message that guest sent. The host treats a missing or unrecognized audience as coarse. Execution permissions continue to follow the authenticated sender.

Private bullets can use up to 200 UTF-16 units and carry an intent of up to 240 characters. They show exact structured paths, the meaningful command inside a recognized shell wrapper, MCP server and tool names, selected tool targets, web queries and readable HTTP(S) URLs. A shell wrapper's POSIX-quoted argument is decoded only if it round-trips as one argument. The host strips URL userinfo and sensitive parameters, masks encoded commands, and checks all selected fields against credential patterns, the private session tag and known turn secrets before display caching or clipping. Image reads show the basename and active or completed status, with the full path in the detail. An untagged retry renders again using current turn state. Tool output, arbitrary argument maps and image data have no display field.

Guest-visible turns use fixed phase and action labels. The server re-evaluates audience in the progress-write transaction, strips tags and free text before persistence, and returns the audience with its response. A downgrade is sticky for the host turn. Current grants also govern the projection of historical message and recipient rows and the live Board, Projects and guest SSE task summaries. Guest history continues to omit operational progress. Progress events carry identifiers and phase only.

## 18. Grok provider (Task #125, Demis #7870, #7906, #7944)

### 18.1 What the probe found

`grok agent stdio` (1.0.100) speaks native ACP v1, so it runs on the existing ACP path with no shim and no second driver.

### 18.2 Provider entry

- **Command:** `grok agent --no-leader --leader-socket {session_dir}/leader.sock stdio`. Legatus expands `{session_dir}` in the provider `command` and in session `args` to that session's state directory, so each session gets its own leader socket (Rick #8260).
- **Profile:** the provider entry declares how `profile_dir` is passed:
  - grok: `"profile_env": "GROK_HOME"`;
  - agy: `"profile_arg": "--gemini-dir"`.

  `GROK_AUTH_PATH` may point at the owner's existing auth file. Legatus never copies or creates credentials (§16).
- **Child environment:** `GROK_SESSION_ID` and `GROK_AGENT` are removed from the final child environment, after the configured `env` is merged, case-insensitively on Windows.
- **Board provider:** `lyra_provider` defaults to `xai` for grok.
- **Read enforcement:** `enforces_read_permission: false` for grok until §18.5 is proven.

### 18.3 Models, effort and usage

- **Catalog source:** when `availableModels` carries flattened `<base> (<effort>)` names, as agy does, the §14.2 path and `session/set_model` stay as they are. Otherwise, as with grok, the catalog comes from ACP `configOptions`:
  - the `model` option, with each model's `_meta.reasoningEfforts`;
  - the `reasoning_effort` option, category `thought_level`.
- **Switching:** grok switches with `session/set_config_option`, using a bare-string `value`.
- **Confirming a switch:** when the provider reports the current model or effort back (grok's `configOptions`), a switch is acknowledged as applied only if that report matches the target; otherwise Legatus reconciles once or reports a mismatch. agy's `session/set_model` returns no state, so its successful response counts as applied, as before (Elon #8381).
- **No change for agy:** a recorded agy handshake must produce a byte-identical catalog and `status.model`.
- **Context:** grok sends no `usage_update`. Each `session/update` may carry `params._meta.totalTokens`, the current window occupancy. Legatus uses the latest positive value during the turn, divided by the model's `_meta.totalContextTokens`. The prompt result's `_meta.usage.totalTokens` sums every API call in the turn, so it is only the fallback when that live sample is absent. An explicit `usage_update` still wins. A later reading below `auto_compact_pct - 10` clears a pause that an earlier full reading had set.
- **Tool kind:** read from `_meta["x.ai/tool"].kind` on `tool_call`, then from the generic `kind`.

### 18.4 How a turn ends (all providers)

The ending is decided by what Legatus did, never by provider labels:

- **A local `cancel()` was requested:** the recorded reason picks the wording. An interrupt from the board or a teammate gives "Stopped on request."; a cancel forced by host shutdown (§16.3) gives the restart sentence. The transport call is the same.
- **No local cancel, and a permission was denied this turn:** the §13.2 denial reply, whatever the `stopReason` is. Grok ends a rejected permission with `cancelled`.
- **No local cancel and no denial:** the final answer if there is one, otherwise the §13.3 fallback.
- The public reply is resolved once, in this order, whatever the `stopReason` (`end_turn`, `cancelled`, `refusal`, ...) and whatever trailing text came with it. A `refusal` never discards a non-empty final answer.

`_meta.cancellationCategory` may be logged locally, but never decides the outcome.

### 18.5 `deny_all` fails closed

- Grok reads files, including a shell `cat`, without `session/request_permission`. So `deny_all` cannot be enforced through ACP permissions alone.
- **Rule:** without enforced read denial, Legatus refuses effective `deny_all` before prompting. Guest deliveries require the separate isolated path in §13.12 and otherwise settle silently.
- **Lifting the rule:** wire grok's `x.ai/hooks` `pre_tool_use` to `deny` every tool under `deny_all`. Set the flag to true only after a probe shows that a read is blocked and the file text never reaches the reply.
- **agy too (Demis #7950):** live agy 1.5.23 reads a workspace file through its `read` tool without asking, and the file text reaches the reply. Its shell `cat` does ask. So agy is `false` as well.
- **Default:** `enforces_read_permission` defaults to `false` for every provider, failing closed. Existing `host.json` files are protected without edits. A provider becomes `true` only after a canary probe shows that both a tool read and a shell read are blocked under `deny_all`.
- **Rollout:** this rule ships as its own hotfix train on live `main`, ahead of Wave 2, because it protects the live agents.

### 18.6 Tests

- Endings: local cancel; a denial with `cancelled`; a denial with `end_turn`; `MidTurnAbort` with no denial.
- Catalog: from `configOptions` for grok, and the byte-identical agy catalog.
- `context_pct` from the live `session/update` occupancy when present, otherwise the prompt result. A multi-call turn does not use the summed `usage.totalTokens`.
- A `deny_all` turn on a provider with `enforces_read_permission: false` never starts the provider turn.
- The child environment lacks `GROK_SESSION_ID` and `GROK_AGENT`.

## 19. Pool quota and account (Owner via Gem #8436, #8443)

### 19.1 Problem

Since the cutover, Legatus check-ins carry neither `usage` nor `account`, so the board's Google pools (1 and 5) went stale. A temporary sidecar on both agy hosts now mirrors check-ins with quota. Legatus takes this over and the sidecar is retired.

### 19.2 Account

- Each session sends `account` `{provider, key, label, subscription}` on **every** check-in once it is known. The server clears the pool key on any check-in without it.
- `provider` is the session's `lyra_provider` (`google` for agy). `key` is `compute_key(account_secret, provider, account_id)`, the same HMAC as lyra-link's `account.py`, so an agent keeps its pool.
- **agy account id:** `id_token_email`, trimmed and lower-cased, from `<profile_dir>/antigravity-cli/antigravity-oauth-token`; otherwise `active` from `<profile_dir>/google_accounts.json`. If neither exists (an interactive macOS session may keep the token in the keyring), the session omits `account` and `doctor` says why.
- Legatus reads only the email field. Token fields are never read into memory beyond the JSON parse, never logged and never sent.
- `account_secret` comes from the credentials or the check-in reply. It is stored with the handle's credentials (`0600`) and never logged. `doctor` shows only the key's first 8 hex characters.
- `label` is omitted, so the server keeps the pool's label. `subscription` is omitted, because `/quota` has no plan tier.
- **Enable per handle (Rick #8452):** `account_report` is a per-session setting and defaults to `false`. The server does not reveal a pool's key, so the check runs after the first report:
  - Enable one handle per pool first. After its first check-in with `account`, Legatus reads `/api/v1/me`.
  - **Same pool id:** the handle is verified, and the owner's pool view shows the member as `detected`. The pool's other handles follow one at a time.
  - **Pool id changed:** Legatus stops sending `account` for that handle at once and records the move in `status`. `doctor` says the owner must move it back or merge the pools.
- **Missing or changed identity:** that handle sends no `account`, and its pool stays on the sidecar. `doctor` says why without printing the email, the key or a token. Only a verified key's first 8 hex characters may appear.

### 19.3 Quota

- The provider entry names a zero-token `quota_cmd`. For agy this is `agy -p /quota --output-format json`, run with the session's profile (`profile_arg` / `profile_env`).
- It runs **once per distinct local identity** every `quota_interval_seconds` (default 180, minimum 60). It runs in a worker thread off the turn and check-in path, with a 30 s timeout. It never starts a provider turn.
- **Two kinds of identity (Rick #8467):**
  - **Local identity** is the account id read from the profile (19.2). Polling and the quota cache use it, and it needs no server check. Quota works with `account_report: false`.
  - **Verified pool membership** comes only from the `/me` check after a handle's first `account` report. It gates account reporting, never polling.
- **Cache per local identity (Rick #8452):** the identity is read before and after each run. If it differs, the result is discarded. If a profile's account changes, its cached sample is dropped and never attached to the new key, and nothing moves silently. A profile without a local identity is polled on its own and never shares a sample.
- **agy parser:** `command.data.groups[].buckets[]` maps to `usage.metrics` as follows. The names match the sidecar's, so the board does not change at cutover.
  - `gemini-weekly` gives "Gemini Weekly", and `gemini-5h` gives "Gemini 5-hour", both in group "Gemini".
  - `3p-weekly` gives "Claude/GPT Weekly", and `3p-5h` gives "Claude/GPT 5-hour", both in group "Claude/GPT".
  - An unknown bucket uses its `name`, clipped to 40 characters, with the group clipped to 32.
  - `remaining_pct = round(remaining_fraction * 100, 1)` and `used_pct = round(100 - remaining_pct, 1)`.
  - `resets_at` is the bucket's `reset_time`, omitted when it is empty or starts with `1970-01-01`. At most 12 metrics are sent.
- Every session sends its profile's latest metrics as `usage`. The server keeps them only from the pool's reporter.
- **Failures:** a timeout, a non-zero exit or a parse failure keeps the last good metrics for 10 minutes, then `usage` is omitted. `QuotaCache.latest()` also drops a cached sample whenever any of its metrics has a `resets_at` already in the past, so the 10-minute grace window never reposts an ended period. The error is logged locally without command output.
- **Fresh versus accepted (Rick #8452):** the 10 minutes count from the last **successful poll**, never from a retry or a check-in. The server refreshes `reported_at` on every accepted submission, so `accepted_usage: true` alone does not prove a fresh measurement. Omitting `usage` does not clear the board's old value; it only stops refreshing it.
- **Providers without a `quota_cmd`** omit `usage`. Grok uses the dedicated unified-credits command and parser in 19.6 once its `quota_cmd` is configured.

### 19.4 Cutover

Per pool, in this order. The sidecar sends no `account`, so it must stop **before** any handle sends one; otherwise each sidecar check-in clears the pool key again.

i. Install the release with `account_report: false`. Legatus and the sidecar both send usage and no account.
ii. The operator confirms that the designated reporter's profile belongs to the pool's account. Retire the sidecar for the pool only after the reporter's own native check-in accepts a sample from a fresh native poll. This bootstrap runs with `account_report: false` and no prior verification, and acceptance confirms the quota write, not pool membership. A non-reporter's `accepted_usage: false` is normal. If a reporter fails, keep its sidecar.
iii. Then enable `account_report` per handle, as in 19.2.
iv. **If a first `account` report moves a handle:** Legatus stops its `account` reports (19.2). To restore coverage, the operator restarts the sidecar for the old pool until the owner moves the handle back on the board. Once it is back, the handle's native usage covers the pool again, still without `account`. A Codex reporter with a saved move verifies its own membership and reporter designation using one background `GET /me` at a time. Heartbeats continue with presence alone during that read. Each verification is bound to its provider connection, including replacements during claim recovery. A replacement waits for any prior read to finish and verifies its own sample independently. The verifier uses a five-second socket timeout without retries and cannot keep the host process alive during shutdown. A later heartbeat uses the verification once, rechecks the bound profile key and sample age, and submits the current sample. The board checks `expected_usage_pool_id` and reporter designation together when writing it. If the board omits `is_pool_reporter`, the moved client keeps withholding the sample. The diagnostic retains the last accepted restoration until that sample expires or contrary evidence arrives. A reconnect response confirming a different pool or loss of reporter designation clears the saved diagnostic before the provider opens. This display state never authorizes a quota write. Coverage counts as restored only when the old pool's designated reporter has a check-in accept a fresh sample; a restarted sidecar alone is not proof. If the moved handle was the pool's only reporter, `status` and `doctor` report the gap until the owner moves it back or designates another reporter (Rick #8474).

### 19.5 Tests

- The parser turns Gem's #8443 sample into the four metrics above, with the 1970 reset omitted.
- The key equals lyra-link's `compute_key` for the same email. The token-file email wins over `google_accounts.json`. No file means no `account`, and `doctor` says why.
- No token field and no secret appear in logs, `status`, `doctor` or the check-in, apart from the account key.
- Once the account is known, every check-in carries it. With `account_report: false`, none does.
- Two handles on one verified account give one quota run per interval. Two accounts give two.
- An account change at the same profile path drops the old sample and attaches nothing to the new key.
- On a host where only one of two handles verifies, only that handle sends `account`, and the other's pool stays as it was.
- A pool id change after the first `account` stops account reporting for that handle and shows up in `status` and `doctor`.
- The grace period counts from the last successful poll. Retries and accepted check-ins do not extend it.
- **Cold start:** from a clean install with `account_report: false` and nothing verified, the reporter reaches its first fresh accepted sample. Then enabling `account_report` covers both outcomes: a matching `/me` verifies the handle, and a changed pool id stops `account` and is reported.
- The timeout, the 10-minute expiry and a parse failure behave as described in 19.3, and no check-in or turn waits on the quota command.

### 19.6 Grok credits

- **Command:** `legatus grok-quota` (`scripts/grok_quota.py`, `legatuslib/grok_quota.py`) runs as the `grok` / `xai` provider's `quota_cmd`, validating the credits payload in-process and printing sanitized `{"metrics":[...]}` row JSON on stdout without starting a turn. `quota.parse_metrics()` handles that existing `metrics` row shape directly without a Grok branch, and providers leave `quota_cmd` unset until configured.
- **Auth (read-only, in-process):** reads `<grok home>/auth.json`, resolving Grok home from `profile_arg` / `profile_env` (`GROK_HOME`) when configured and otherwise `<home>/.grok`. Matches entries whose JSON object key starts with `https://auth.x.ai::`, whose value `key` is a three-part base64url JWT, and whose `expires_at` is in the future (parsed via one shared ISO-8601 helper mapping trailing `Z` -> `+00:00`, truncating fractions to 6 digits for `fromisoformat`, and refusing naive timestamps), selecting the matching entry with the latest `expires_at`. Never reads, sends, copies, or logs `refresh_token`, email, `user_id`, or `team_id`, and never refreshes tokens. Refuses with a non-zero exit and a fixed diagnostic if `auth.json` is missing, a symlink, group- or world-readable (`0644` / ACL), or has no valid unexpired entry.
- **Request:** `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits` with `Authorization: Bearer`, `Accept: application/json`, and `User-Agent: legatus-grok-quota/1`. Both the host and `format=credits` query are pinned and not configurable (tests may target a loopback HTTP server). Redirects are disabled, the timeout is 20 s, HTTPS is enforced off-loopback, and responses are capped at 64 KiB; tokens and response bodies are never logged.
- **Credits validation (`grok_quota`):** requires a `config` object with `isUnifiedBillingUser is True` (refusing `False` and non-`credits` `monthlyLimit` payloads). Validates `creditUsagePercent` is finite in `0..100` and sets `used_pct = round(x, 1)` and `remaining_pct = round(100 - x, 1)`. Maps `currentPeriod.type` (`USAGE_PERIOD_TYPE_WEEKLY` -> `Weekly window`, `USAGE_PERIOD_TYPE_MONTHLY` -> `Monthly window`, `USAGE_PERIOD_TYPE_DAILY` -> `Daily window`, `USAGE_PERIOD_TYPE_FIVE_HOUR` -> `5-hour window`; unknown types refuse), checks `currentPeriod.end` via the shared timestamp helper (refusing ended or naive periods) and preserves the original `resets_at` string clipped to 64 characters, and sets `group` from `productUsage[0].product` clipped to 32 characters when it is a string. Emits exactly one metric and never reads `onDemand*`, `prepaidBalance`, or `topUpMethod`.
- **Cache & reporting:** `QuotaCache.latest()` drops any sample whose metric `resets_at` is already in the past (19.3). Every grok session attaches its latest `usage` on check-in and the server retains only the pool reporter's.

## 20. Model kept across reconnects; ACP kept across board outages (Owner #8638, Gem #8643)

### 20.1 The selected model survives a restart or reconnect

- **Problem:** every fresh ACP connection (`session/new` or `session/load`) starts on the provider's default model. The board's last directive is already `applied`, so Legatus never sends `session/set_model` again, and the agent silently reverts on each restart or reconnect.
- **Rule:** each session saves its last **confirmed** selection `{model, effort, target_id}` in `sessions/<handle>/`, written only after a switch is confirmed (§18.3).
  - After every ACP open, and before the first prompt or check-in that reports `status.model`, Legatus compares the provider's current model with the saved selection. If they differ, it re-applies the saved selection through the normal switch path, with the same confirmation.
  - **Validate against the fresh catalog.** If the saved model or effort is no longer offered, Legatus keeps the provider default. It reports that model truthfully, and `status` and `doctor` show "saved model unavailable". A missing model never blocks startup or turns. For Codex, a valid continuation cursor can still resolve a saved selection. If the target has yet to appear, its first prompt stays queued across pages and their retry delays. Presence continues during discovery.
  - **A pending board directive wins.** If the check-in reply carries a newer request, that request is applied instead, and becomes the saved selection once it is confirmed.
  - **No saved selection** (first start): Legatus behaves as today.
  - **One decision per connection (Rick #8659):** each new ACP connection makes exactly one model decision before its first prompt. A pending directive is reconciled first. The old model is never restored even briefly. A late confirmation from a previous connection never overwrites the new choice.
  - Only a provider-confirmed selection on **this** session is saved.
  - "Unavailable" needs a complete fresh catalog that lacks the target. A missing or partial catalog is not evidence that a model was removed, so the saved selection is kept and retried at the next open.
  - A restore that times out and reopens the child does not start a second restore recursively. The session stays held, with no prompt released, until that one decision settles.
- **Tests:** a host restart and an ACP reconnect each restore the saved model and effort before the first prompt; a restore timeout that reopens the child gives no recursive switch and no prompt before the decision; an unavailable catalog keeps the saved selection; a saved model missing from the new catalog leaves the session up and is reported; a pending directive beats the saved one; the agy catalog stays byte-identical.

### 20.2 A board outage never restarts a healthy ACP child

- **Problem:** `Session.run()` closes the adapter in the `finally` of its outer loop. A transient `LyraError` during a server deploy therefore tears down and respawns healthy `agy acp` children, even though the host did not restart.
- **Rule:** transient board or network failures retry with the existing backoff (1, 2, 4, then 30 s) **inside** the loop, while the ACP connection stays open. Transient means status `0`, `408`, `429` or `5xx`, a connection error, or a timeout.
  - The adapter closes only on an ACP transport or process failure, a revoked credential (`401` / `403`), a stop or shutdown, or a configuration change that needs a new child.
  - A turn that finishes while the board is down keeps its reply in the ledger (`reply_pending`) and delivers it once, on recovery. A transport retry consumes no provider turn. A policy rejection follows §20.3.
  - **One visible reply, not one HTTP attempt (Rick #8659):** a transient outage never uses up the delivery retry budget and never ends in `reply_unconfirmed`. Every retry reuses the reply's original message id and idempotency key, so a reply the board committed whose response was lost is not posted twice.
  - **Credential versus reply errors:** a session-wide credential rejection (`401`, or a `403` for a revoked token) stops the session. A reply-specific `403 not_member` fails that one reply: it is recorded and reported, never retried forever, and the child is not restarted.
- **Tests:** a board outage of 60 s keeps the same child PID and session id before and after, and check-ins resume; a turn finishing during the outage is delivered exactly once afterwards; an outage longer than the old retry budget still gives one visible reply; a board that commits the reply but loses the response gives one visible reply and one provider prompt; a `401` still stops the session; a reply-specific `403 not_member` neither restarts the child nor retries forever; an ACP crash still reopens the child.

### 20.3 Policy rejection of a final reply (Task #229)

Legatus advertises `hook_repair` at check-in. After HTTP 422 `policy_rejected`, Legatus checks the same `deny_all` capability required for a normal turn (§18.5). A capable provider can run one tool-denied revision in the same context. Only the rule name, action and hint go into the prompt. The ledger reserves the attempt before dispatch. Only a `hard_block` replaces the draft with a safe notice naming the rule and referring the Owner to Work Inspector; that notice is posted when no revision runs and after a second hard block. A `repair_or_mark` rejection keeps the masked draft. When no revision can run (no session, no verified tool denial, a changed context or a restart) or the revision fails, Legatus resends that original draft with `hook_fallback: true` and records `hook_rule_id`. A second repairable rejection posts the revised final with `hook_fallback: true`. A marked resend rejected by a rule that has since become a hard block posts the safe notice. Every send retains the original client message ID. Silent acknowledgements and connector cancellation notices keep their usual settlement and discard the kept draft.

During board outages the ledger holds a masked draft with a separate, owner-private, single-use pad. Settlement and replacement discard the old pad. At startup and after a board outage, a successful check-in renews the host's capability before outbox replay. A host with pending board work and no provider connection authenticates to the board and checks in as detached. It delivers finished replies, sends pending silent acknowledgements and confirms previously accepted replies before starting the provider. A failed check-in leaves pending records intact. Recovery prunes orphan pads and reads pre-upgrade plaintext records. If the provider context has changed, or the worker stopped during the reserved repair, recovery posts the safe notice for a hard block and the marked original for a repairable rule. A replay rejected by the board on Codex or an ACP without verified tool denial does the same before provider startup. If the provider fails to start with repairs queued, the host finalizes every saved notice or marked original before sending them with their original keys. A downgraded connector can read the ordinary restart notice in the pending record.

## 22. Claude Code provider (Task #144, Owner #10969)

Evidence, rejected alternatives (`claude-agent-sdk`, `@agentclientprotocol/claude-agent-acp`) and live C4 probe shapes are recorded in `SPIKE_144.md`. No server changes.

### 22.1 Choice and scope

- **Chosen: Option C (`kind: "claude"`),** a stdlib-only adapter (`claude.py`) speaking `claude` CLI stdio NDJSON (`stream-json` + `control_request`), mirroring `codex.py` (§12). It selects `ClaudeSession`, reports `runtime: "claude-stream-json"`, and defaults `lyra_provider` to `"anthropic"`.
- **Antigravity stays on `agy acp` (ACP v1);** no SDK migration (`SPIKE_144.md` §1, §5.1–§5.2).
- **Rollout gates (operational, not code):** signing in the Legatus-owned `profile_dir` (which creates a new credential on the C4 host), moving any C4 session onto Legatus, and enabling `allow_all`/`full_access` or `allow_bypass: true` on a C4 session each require explicit approval from the C4 account owner.

### 22.2 Config and launch

- **Provider entry (`config.py`):** `"kind": "claude"`, single-element `"command": [<claude binary>]` (extra provider or session `args` are refused so config cannot inject `--bare`, `--add-dir`, `--permission-mode`, `--setting-sources`, `--strict-mcp-config`, `--mcp-config`, `--settings` or tool overrides), `"profile_env": "CLAUDE_CONFIG_DIR"` (default; `"profile_arg"` and explicit `CLAUDE_CONFIG_DIR` in `env` are refused — use `profile_dir`), **required** `"profile_dir"`, and optional `"allow_bypass": false` (default `false`; opt-in requires the C4 account owner's OK).
- **Exact child argv** (no shell, `cwd=workspace`, stderr piped and drained continuously in memory — never written to any file or persistent log; **sanitize before every persistent sink**, keeping only a bounded in-memory buffer for the §22.9 startup resume-rejection check and logging only fixed diagnostic tokens plus stderr line/byte counts; POSIX `start_new_session=True` / Windows Job Object per §12.4):
  `[command[0], "--output-format", "stream-json", "--input-format", "stream-json", "--verbose", "--include-partial-messages", "--permission-prompt-tool", "stdio", "--setting-sources", "user", "--strict-mcp-config"]`, plus `["--allow-dangerously-skip-permissions"]` **only** when `allow_bypass: true` (§22.5), plus `["--resume", session_id]` on reconnect (§22.9).
- **`profile_dir`, owned settings, workspace disjointness and `CLAUDE.md`:** `profile_dir` is **required** for `kind: "claude"` (missing `profile_dir` is refused at config load); it is a Legatus-owned `CLAUDE_CONFIG_DIR` signed in once by the account owner, must exist and pass `check_private(directory=True)`, and is exported as `CLAUDE_CONFIG_DIR`. At config load (`config.py`), resolve `profile_dir` via realpath (`resolve(strict=True)`) and verify it is strictly outside **every** configured workspace root (`cfg["workspaces"]`), **every** configured session `workspace`, and **any** configured additional directory in **both directions**: neither may equal or contain the other (`not p.is_relative_to(d) and not d.is_relative_to(p)`), refusing config load otherwise; `--add-dir` and `permissions.additionalDirectories` remain refused. Legatus never copies credentials or starts a login flow. Launching with `--setting-sources user --strict-mcp-config` ensures project/local settings (`.claude/settings.json`, `.claude/settings.local.json`), workspace `.mcp.json` and project `CLAUDE.md` never load, so a `workspace_write` turn cannot plant workspace hooks, allow rules or MCP configs for the next turn; workspace guidance goes through the Legatus introduction (§13). Never pass `--bare` (disables OAuth/keychain sign-in, `SPIKE_144.md` §2.1), and refuse it if ever present.
- **Open-time `<profile_dir>/settings.json` validation:** at every `open()` (and in `doctor`/`probe`), validate `<profile_dir>/settings.json` if present (absent is valid). Refuse `open()` as `incompatible` (`claude_settings`, fixed diagnostic — never log file contents or values) if `<profile_dir>/settings.local.json` or `<profile_dir>/.mcp.json` exists, if `settings.json` is a symlink or fails `check_private()` or is not a valid JSON object, or if it contains **any** disallowed key: `hooks`, `permissions` (`permissions.allow`, `permissions.defaultMode`, `permissions.additionalDirectories`), `apiKeyHelper`, `awsAuthRefresh`, `awsCredentialExport`, `otelHeadersHelper`, `env`, `enabledPlugins`, `extraKnownMarketplaces`, `mcpServers`, `enableAllProjectMcpServers`, `enabledMcpjsonServers`, `statusLine`, `fileSuggestion`, or any other credential, helper, auth or command key (case-insensitive match on `*helper`, `*command`, `*auth*`, `*credential*`, `*token*`, `*key*`).
- **Managed-settings detection (`open()`, `doctor`, `probe`):** because enterprise/managed policies merge above user settings and cannot be turned off via `--setting-sources user`, check every documented Claude Code managed-settings source for the current OS plus the server-managed cache before spawn (and in `doctor`/`probe`). Refuse as `incompatible` (`claude_managed_settings`, §23.6 latch; fixed diagnostic naming only the source class, never contents or values) if **any** managed source exists (or is present and unreadable — fail closed):
  - **macOS:** `/Library/Application Support/ClaudeCode/managed-settings.json`, drop-in dir `/Library/Application Support/ClaudeCode/managed-settings.d/` (`https://code.claude.com/docs/en/settings`), `/Library/Application Support/ClaudeCode/managed-mcp.json` (`https://code.claude.com/docs/en/mcp`), and MDM/Managed Preferences domain `com.anthropic.claudecode` (`/Library/Managed Preferences/com.anthropic.claudecode.plist`, `/Library/Managed Preferences/<user>/com.anthropic.claudecode.plist`, `/Library/Preferences/com.anthropic.claudecode.plist`, `~/Library/Preferences/com.anthropic.claudecode.plist`, plus querying domain presence via `defaults read com.anthropic.claudecode` / `CFPreferences` without logging output; `https://code.claude.com/docs/en/settings`);
  - **Linux / WSL:** `/etc/claude-code/managed-settings.json`, drop-in dir `/etc/claude-code/managed-settings.d/` (`https://code.claude.com/docs/en/settings`), and `/etc/claude-code/managed-mcp.json` (`https://code.claude.com/docs/en/mcp`);
  - **Windows:** `C:\Program Files\ClaudeCode\managed-settings.json`, `C:\Program Files\ClaudeCode\managed-settings.d\` and `C:\Program Files\ClaudeCode\managed-mcp.json` (plus deprecated legacy `C:\ProgramData\ClaudeCode\managed-settings.json`, `managed-settings.d\` and `managed-mcp.json`), and Windows Registry policy keys `HKLM\SOFTWARE\Policies\ClaudeCode` and `HKCU\SOFTWARE\Policies\ClaudeCode` via stdlib `winreg` (`https://code.claude.com/docs/en/settings`, `https://code.claude.com/docs/en/mcp`);
  - **Server-managed cache (all OSes):** `<profile_dir>/remote-settings.json` (`https://code.claude.com/docs/en/server-managed-settings`), kept as an extra layer even though eligible Team/Enterprise accounts fetch server-managed settings at startup, poll hourly during active sessions, and may apply them without writing this cache (closed below via pre-launch `claude_managed_eligible`).
- **Child environment (`provider_environment`):** after merging configured `env`, strip (case-insensitively on Windows):
  - `RESERVED_ENV` (with `LYRA_LINK_STATE_DIR` re-injected for the session CLI root, §13.6);
  - `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` (prevents silent switch onto API billing);
  - `ANTHROPIC_PROFILE`, `ANTHROPIC_CONFIG_DIR`, any inherited `CLAUDECODE` and `CLAUDE_CODE_*` session variables (including `CLAUDE_CODE_OAUTH_TOKEN`, preventing alternate server-managed credential channels; verified in live C4 probe).
  Set `CLAUDE_CONFIG_DIR` to `profile_dir`, and force `DISABLE_UPDATES=1` and `DISABLE_AUTOUPDATER=1`. Strip any inherited or configured `DISABLE_AUTO_COMPACT` so Claude Code's own auto-compact stays on (§22.7, Task #439). One-shot Guest runs still set it to `1`.
- **Active auth and plan-eligibility verification before first dispatch:** inside `open()` on **every** start (and in `doctor` and `probe`), after settings validation and OS/cache managed-settings detection and before spawning the interactive child, run `[command[0], "auth", "status"]` (no shell, `cwd=workspace`, 10 s timeout, exact child environment from `provider_environment`). Parse JSON stdout in memory without ever logging stdout or stderr. Require `loggedIn is True`, `authMethod == "claude.ai"` and `apiProvider == "firstParty"`; any other outcome (non-zero exit, timeout, invalid JSON, API-key/helper auth, or non-`firstParty` provider) refuses `open()` with `auth_required` (fixed diagnostic only). Next, per Anthropic's server-managed settings eligibility rule (*"Server-managed settings are available for Claude for Teams and Claude for Enterprise customers."*, `https://code.claude.com/docs/en/server-managed-settings`), require `subscriptionType` to be a string in the closed individual-plan allow-list `{"pro", "max"}` (live C4 probe showed `"max"`). Refuse `"team"`, `"enterprise"`, any other value, or a missing/non-string value as `incompatible` (`claude_managed_eligible`, §23.6 latch; fixed diagnostic only — never log raw output or values), while keeping `<profile_dir>/remote-settings.json` detection (`claude_managed_settings`) as an extra layer.

### 22.3 Wire

- **Framing:** `\n`-delimited UTF-8 NDJSON over stdin/stdout with an 8 MiB line cap (`MAX_LINE`, matching `jsonrpc.py`). Oversized or malformed JSON lines fail the connection (`TransportError`).
- **Unknown frames:** unknown top-level `type` or `system.subtype` values are skipped without failing the turn, counted per connection (`unknown_frames`), and forwarded to the §23 probe observer when attached.
- **Outbound `control_request`:** `{"type": "control_request", "request_id": "req_<n>", "request": {"subtype": ...}}` with monotonic per-connection ids and per-request `control_timeout` (default 30 s unless bounded by a shorter turn-cancel deadline, §22.4). Matches `type == "control_response"` on `response.request_id`; `response.subtype == "error"` raises `RpcError` without logging or forwarding raw error text.
- **Inbound `control_request`:** only `can_use_tool` and `hook_callback` are handled (§22.5), replying with `{"type": "control_response", "response": {"subtype": "success", "request_id": <id>, "response": <payload>}}`. Any other subtype gets `{"subtype": "error", "request_id": <id>, "error": "unsupported:<subtype>"}`.
- **Connection isolation and late responses:** each child process owns an isolated NDJSON connection object (`conn`) with its own `request_id` sequence (`req_1`, ...) and waiter tables bound strictly to `adapter.connection is conn`. Late `control_response` (even for a colliding `req_1`), `result`, `assistant` or `rate_limit_event` frames arriving from a closing or superseded connection are discarded without resolving active waiters, triggering duplicate terminal events or attributing quota; every turn produces **exactly one** terminal outcome.
- **Sentinel and EOF:** the NDJSON transport exposes the same `.closed`, `.disconnected`, `.close()` and `.terminate()` contract as `jsonrpc.Connection` on `adapter.connection`. Child EOF or exit marks `connection.closed = True` and fails all pending control and turn waiters with `TransportError("agent_exited")`, preserving `host.py`, `session.py` and `compaction.py` liveness and identity checks (`adapter.connection is conn and not conn.closed`). Stop closes stdin first (wait 5 s), then terminates the process tree (§12.4).

### 22.4 Turns and interrupt

- **Prompt:** send `{"type": "user", "session_id": <session_id or "">, "message": {"role": "user", "content": <prepared_text>}, "parent_tool_use_id": null}` using `prepare_prompt` (§13.6, §13.11, §15.2). No per-turn timeout; the 10-minute §5 stall detector applies.
- **Completion:** a turn ends once on `type == "result"` (or terminal interrupt cancellation below). Resolve the public reply once via §18.4 (local `cancel()` wins first, then permission denial §13.2, then the error table below, then final answer text / exact `<no-reply>` → 👍 §15 / §13.3 fallback).
- **Interrupt (shared 10 s deadline):** `cancel()` sets `_stop_requested = True` and sets one shared deadline `deadline = monotonic() + CANCEL_GRACE` (10 s) covering the entire interrupt exchange: sending `control_request {"subtype": "interrupt"}`, waiting for its `control_response` (bounded by the remaining deadline, never a separate 30 s `control_timeout`), and waiting for the terminal `result` (bounded by the same remaining deadline). If sending fails, `control_response` errors, or the shared deadline expires before `result`, immediately call `connection.terminate()`, emit **exactly one** terminal `turn.finished` (`stop_reason: "cancelled"`, `cancel_reason`), and let the session loop reopen with backoff (1, 2, 4, max 30 s).
- **Result subtype and error mapping** (**sanitize before every persistent sink**: never persist raw `result.errors`, `control_response.error`, `claude auth status` output, `<profile_dir>/settings.json` or managed-settings contents, or child stderr into Legatus logs, per-session log files, `status.json`, `doctor`, session files, probe runs/snapshots/artifacts, or Lyra replies; record only fixed/sanitized diagnostic tokens — `error_kind`, `subtype`, numeric `api_error_status`, `stop_reason`, `terminal_reason` — plus stderr line/byte counts, and emit fixed sentences via `events.Summary`; child stderr is drained continuously in memory without disk writes, inspected solely in a bounded in-memory buffer for the §22.9 startup resume-rejection check, and discarded thereafter):

  | `result` / `assistant.error` condition | `error_kind` |
  | --- | --- |
  | `subtype == "success"` and not `is_error` | normal end (`stop_reason` / §18.4) |
  | `api_error_status == 429` or `assistant.error` in `("rate_limit", "billing_error")` | `quota` |
  | `api_error_status` in `(401, 403)` or `assistant.error == "authentication_failed"` | `auth_required` |
  | `terminal_reason == "context_limit"` or `stop_reason == "model_context_window_exceeded"` | `context_full` |
  | `api_error_status >= 500` or `assistant.error == "server_error"` | `upstream` |
  | `is_error == true` or `subtype` starting with `"error_"` (`error_during_execution`, `error_max_turns`, `error_max_budget_usd`, `error_max_structured_output_retries`) | `model_error` |

### 22.5 Permissions

- **The `PreToolUse` hook is the primary enforcement point, and Legatus's hook is the only hook.** With `--setting-sources user --strict-mcp-config`, open-time `<profile_dir>/settings.json` validation, open-time OS/cache managed-settings absence (`claude_managed_settings`) and open-time individual-plan `subscriptionType` allow-list enforcement (`{"pro", "max"}`, `claude_managed_eligible`, §22.2), no other hook (including diskless server-managed hooks) can run or rewrite `updatedInput`, and no `permissions.allow` rules exist — so `can_use_tool` is a true second gate while `PreToolUse` gates built-in read auto-allows (`Read`/`Glob`/`Grep`) and subagents (`parent_tool_use_id != null`). `initialize` registers `hooks: {"PreToolUse": [{"matcher": null, "hookCallbackIds": ["legatus_policy"], "onFailure": "block"}]}`.
- **`profile_dir` protection and `workspace_write` `execute` boundary:**
  - **Second layer in policy:** pass `protected_dirs=(profile_dir,)` into the shared policy gate (`policy.permission_choice` / `PreToolUse` + `can_use_tool`) so that **before** any allow decision across all hook-gated tiers, any write tool (`edit`, `delete`, `move` — Claude `Edit`, `Write`, `MultiEdit`, `NotebookEdit` — or any non-read tool carrying a path parameter) whose resolved target path (resolving relative paths against `workspace` and following symlinks / parent realpaths) equals or falls inside `profile_dir.resolve()` (or fails resolution) is **denied** (`denied: true` → §13.2).
  - **`workspace_write` and `execute` (`policy.py` audit & consequence):** in `connectors/legatus/scripts/legatuslib/policy.py`, `workspace_write` admits **only** `READ_ONLY` (`read`, `search`, `think`) plus in-workspace `edit`/`delete`/`move` via `_workspace_edit(...)` and **does not admit `execute` (`Bash`)** (nor `fetch` or `other`/MCP). **Consequence:** a `workspace_write` turn cannot use shell execution (`Bash`) to touch `<profile_dir>/settings.json` or plant escaping symlinks, and file-edit tools targeting `profile_dir` (directly or via workspace symlinks) are blocked by both config-load disjointness (§22.2) and the policy `profile_dir` write denial. By contrast, `allow_all` and `full_access` **do** admit `execute` (`Bash`), where an OS-user shell command can still access `profile_dir` on disk — which is why enabling `allow_all`/`full_access` on C4 requires the §22.1 account-owner rollout gate and `open()` re-validates `<profile_dir>/settings.json` before every child start (§22.2).
- **All 5 tiers (`session.turn_policy`), bypass opt-in only:**
  - **Default (`allow_bypass: false`):** never launch with `--allow-dangerously-skip-permissions` and never send `bypassPermissions`. Send `set_permission_mode {"mode": "default"}` before every prompt; `allow_all` and `full_access` simply answer allow in the hook and `can_use_tool`, eliminating bypass carry-over risk by default.
  - **Opt-in (`allow_bypass: true`, requires C4 account owner OK):** `allow_all` and `full_access` turns send `set_permission_mode {"mode": "bypassPermissions"}` (all other tiers send `"default"`). The turn's `finally` resets via `set_permission_mode {"mode": "default"}` before the next turn; if resetting fails, close the connection so bypass mode can never leak.
- **Shared policy evaluation (main thread and subagents):** both inbound `hook_callback` (`input.tool_name`, `input.tool_input`) and inbound `can_use_tool` (`tool_name`, `input`) gate every tool — including `Read`, `Glob`, `Grep` and subagent tool calls (`parent_tool_use_id != null`) — by mapping to a Legatus tool descriptor (`kind`, `locations`, `rawInput`) and calling `policy.permission_choice(..., policy=self.policy, workspace=self.workspace)` (denying any callback outside an active prompt turn). Denials return `hookSpecificOutput.permissionDecision: "deny"` or `{"behavior": "deny", "message": "denied by host policy"}` and emit `approval.decided` (`denied: true`) for §13.2.
- **Interactive tools always denied:** nobody can answer `AskUserQuestion` or `ExitPlanMode` in a headless turn. Deny both in `PreToolUse` and `can_use_tool` across all 5 tiers (before `policy.permission_choice`, without tripping §13.2 refusal override) with a fixed message instructing the agent to send a Lyra `lyra-questions` card instead.
- **Mandatory fail-closed hooks (every tier):** `hooks` are mandatory across **all** 5 tiers (`deny_all`, `read_only`, `workspace_write`, `allow_all`, `full_access`); there is no per-tier hookless fallback. If `initialize` fails to confirm fail-closed hook support (`hooks_applied is False` or `hook_on_failure_supported` is not `True`), close the child and refuse `open()` as `incompatible` (`claude_hooks`) under the §23.6 latch. Once `open()` succeeds, `enforces_read_permission` is `True` on that connection.

### 22.6 Models and effort

- **Catalog:** built at `initialize` from `response.models` (`ClaudeChoices(ModelChoices)`): `value` → model id, `displayName` → label, `description`, and `supportedEffortLevels` when `supportsEffort` is truthy (`efforts: []` otherwise, as with Haiku in `SPIKE_144.md` §5.3).
- **Model switch:** `control_request {"subtype": "set_model", "model": <id>}` when idle.
- **Effort switch:** `control_request {"subtype": "apply_flag_settings", "settings": <dict>}` setting `effortLevel`, merged with any other active session flag settings (in particular preserving `ultracode: true` when enabled, since CLI `>=2.1.284` clears omitted keys, `SPIKE_144.md` §2.3).
- **Reconnect persistence (§20):** persists confirmed `{model, effort, target_id}` in `claude-session.json` and runs the §20.1 single-decision restore before the first prompt after every open/reconnect.

### 22.7 Compaction (§21)

- **Native auto-compact (Task #439):** Claude Code compacts its own context, also in the middle of a turn, and then continues the same turn. By default its window is `auto`: about 400K tokens on current 1M models, so it compacts near 367K. Legatus used to switch this off and compact only between turns, so one long turn could fill the context and every later turn failed with "Prompt is too long". A `compact_boundary` with `trigger: "auto"` during a prompt emits `session.compacted` (team memory and the introduction are sent again on the next turn) and doesn't end the turn. The summary arrives as a synthetic `user` text frame and is never shown.
- **Legatus threshold:** keep `auto_compact_pct` unset (`null`) for Claude sessions. The board's manual Compact control still works.
- **Advertised:** `compact_advertised` is `true` only when `cfg["compact"]` is true (default) and `initialize.commands` includes `compact`.
- **Trigger:** `compact(timeout)` sends `user` frame `"/compact"` and waits for `system:compact_boundary` followed by a non-error `result` within `timeout` (default 300 s). Missing `compact_boundary` or an error `result` raises `TransportError("compact_rejected")`; timeout or cancel closes the connection.
- **Context %:** `result.usage` and `modelUsage` sum every API call in a turn, so they overstate occupancy on multi-step turns. Compute `context_pct` from the **last API call of the turn**: the final top-level (`parent_tool_use_id == null`) `assistant` frame's `message.usage` (`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`) divided by the active model's `modelUsage[<model>].contextWindow`. Right after compaction, use `compact_boundary.compact_metadata.post_tokens` against `contextWindow` when present. Never call `get_context_usage` every turn — it costs extra API calls (`SPIKE_144.md` §2.4).

### 22.8 Events (§17, §17.9)

Translate stream-json blocks through `events.normalize` so §17.8 redaction, §17.9 web rules and §17.10 `progress_audience` apply identically to ACP and Codex:

| Claude `stream-json` frame / block | Legatus event / action |
| --- | --- |
| `system:init` | capture `session_id` (and initial `model` if present) |
| `stream_event` `thinking_delta` / `assistant` `thinking` block | `agent_thought_chunk` → `activity.headline` (suppressed for guests) |
| `stream_event` `text_delta` | `agent_message_chunk` → `message.delta` |
| `assistant` `message.usage` (`parent_tool_use_id == null`) | latch latest per-call input/cache tokens for §22.7 `context_pct` |
| `assistant` `tool_use` / `server_tool_use` block | `tool_call` (`in_progress`) → `tool.started` / `tool.intent` |
| `user` `tool_result` block (matched by `tool_use_id`) | `tool_call_update` (`completed` / `failed` on `is_error`) → `tool.finished` |
| `system:compact_boundary` | mark `compacted = True`; update `context_pct` from `post_tokens` if present |
| `rate_limit_event` (`rate_limit_info`) | update in-band pool quota sample (`utilization`, `resetsAt`, `rateLimitType`) |
| `result` | compute `context_pct` against `modelUsage` `contextWindow`, emit `message.final` + `turn.finished` (or `error`) |

- **Subagent frames (`parent_tool_use_id != null`):** `assistant` and `user` frames carrying a non-null `parent_tool_use_id` belong to subagents (`Task` / `Agent` tool). Map their tool calls and results nested under the parent step (`parent_id: parent_tool_use_id`) through the same `events.normalize` / `websteps.py` redaction and §17.10 guest coarse rules; never let subagent text or `message.usage` overwrite the main turn's final reply or `context_pct`. Subagent tool calls are gated by the same `PreToolUse` hook (§22.5).
- **Web and internal tools (§17.9, §22.13):** `Read`/`Glob`/`Grep`/`NotebookRead` → `read`; `Skill`/`Task`/`Agent`/`TodoWrite`/`ToolSearch` → `think` (internal tools in `READ_ONLY`, allowed under `read_only`/`workspace_write` and denied under `deny_all` in both `profile_dir` and host mode; every downstream tool call they trigger still passes through `PreToolUse`); `Edit`/`Write`/`MultiEdit`/`NotebookEdit` → `edit`; `Bash` → `execute` (`rawInput: {command}`); `WebSearch` → `search` (`rawInput: {query: input.query}`); `WebFetch` → `fetch` (`rawInput: {url: input.url}`); unknown/`mcp__*` → `other`. Both `WebSearch` and `WebFetch` go through `events._web_details` / `websteps.py` (`query_credentials`, `public_domain`, private-host suppression, guest coarse fallback); tool output never enters progress fields.
- **Quota display:** `rate_limit_event` maps `rate_limit_info` (`rateLimitType`, `utilization`, `resetsAt`) into a `quota.Sample` bound strictly to the connection's frozen identity (`connection_identity`, §22.10), mirroring `codex.py` `usage_for_checkin()` without extra CLI polling.

### 22.9 Resume

- **Session file:** `sessions/<handle>/claude-session.json` (owner-only via `config.session_filename(cfg)`), storing `id` (`session_id`), `identity`, `header_tag`, `introduction_version`, confirmed `selection` (§20.1) and compaction state.
- **Reconnect:** capture `session_id` from `system:init` (updated if `result.session_id` arrives). When reopening with a saved `id` matching `identity`, spawn with `--resume <session_id>`. If `--resume` succeeds and reports a different `session_id`, adopt and persist the new id and keep going (CLI versions have differed on id rotation).
- **Exact resume-rejection evidence:** clear the saved `session_id`, reopen fresh without `--resume` and re-issue the v3 introduction **only** when `--resume <session_id>` is explicitly rejected **before any `user` prompt is written to stdin**:
  i. `initialize` returns a `control_response` error indicating an unknown/invalid/expired session;
  ii. a pre-prompt `result` frame arrives with `is_error: true` and an invalid/missing-session error before any prompt is sent; or
  iii. the child exits non-zero during `--resume` startup (before `initialize` succeeds and before any prompt is sent) with stderr matching the adapter's closed invalid/missing-session pattern (checked in memory only, never logged raw).
- **Non-rejection failures (keep session, never replay prompt):** EOF/crash without explicit resume rejection, startup/control/turn timeout, `auth_required`, `incompatible` (`claude_hooks`, `claude_settings`, `claude_managed_settings`, `claude_managed_eligible`, `claude_field:<path>`), and **any** failure occurring after a `user` prompt has been written to stdin must **not** discard the saved `session_id` and must **not** replay a prompt that may already have run.

### 22.10 Sign-in and pool (§19)

- **Account detection & connection-pinned identity:** parameterize `lyralib.account._detect_anthropic(claude_config_dir=None)` (mirroring `_detect_openai(codex_home=None)`) to read `<profile_dir>/.claude.json` (defaulting only inside `lyralib.account` when called without a dir), deriving the HMAC pool key from `oauthAccount.accountUuid` and `oauthAccount.organizationUuid` (plus non-PII `label` and `subscription`), and wire `quota.local_identity()` for `claude` / `anthropic`. Inside `open()`, immediately after `claude auth status` passes (§22.2), capture `connection_identity` once from `profile_dir` and freeze it on the connection object (`conn`). Every `rate_limit_event` binds its `quota.Sample` only to that `conn`'s frozen `connection_identity` — never re-reading `profile_dir` at event time; if the on-disk profile changes (`A -> B` while A's child is still running), A's quota events are dropped and never attributed to `B`.
- **Privacy (sanitize before every persistent sink):** never persist in logs, per-session log files, `status.json`/`status`/`doctor`, session files, probe runs/snapshots/artifacts, or Lyra replies any `emailAddress`, OAuth tokens, raw UUIDs, `claude auth status` stdout/stderr, `<profile_dir>/settings.json` or managed-settings contents, raw `errors` or child stderr — only fixed/sanitized diagnostic tokens, the HMAC pool key (`compute_key`), `label`, `subscription` and sanitized `rate_limit_event` percentages.

### 22.11 Versions (§23)

- **Version and pin:** `version_cmd` defaults to `[command[0], "--version"]` (`version_source: "version_cmd"`, `protocol: "claude-stream-json"`). Hosts pin the CLI binary with `DISABLE_UPDATES=1` / `DISABLE_AUTOUPDATER=1` and upgrade only via the §23.4 canary.
- **Canonical probe shape paths (`probe.py`):** follow §23.3's `Shape` builder with `subtype` added alongside `("method", "sessionUpdate", "type", "kind")` for enum-label tracking (`<path>.subtype=<label>`):
  - `control_request` routes to `<dir>/control_request/<subtype>` (e.g. `out/control_request/initialize`, `in/control_request/hook_callback`, `in/control_request/can_use_tool`), storing `(dir, request_id) -> subtype` in memory only;
  - `control_response` correlates `(opposite_dir, response.request_id)` to route to `<dir>/control_response/<orig_subtype>` (recording `response.subtype=<success|error>`, stripping raw `response.error` strings and recording `control_error` in `self.errors`);
  - `system` routes to `<dir>/system/<subtype>` (e.g. `in/system/init`, `in/system/compact_boundary`);
  - `assistant`, `user`, `stream_event`, `result` and `rate_limit_event` route to `<dir>/<type>` (tracking `event.type=<label>`, `delta.type=<label>`, `content[].type=<label>` and `result.subtype=<label>`).
- **`PROBE_NAMES["claude"]`:** complete closed vocabulary (`control_request`, `control_response`, `system`, `assistant`, `user`, `stream_event`, `result`, `rate_limit_event`, `init`, `compact_boundary`, `initialize`, `interrupt`, `set_model`, `set_permission_mode`, `apply_flag_settings`, `can_use_tool`, `hook_callback`, `success`, `error`, `error_during_execution`, `error_max_turns`, `error_max_budget_usd`, `error_max_structured_output_retries`, `type`, `subtype`, `request_id`, `request`, `response`, `callback_id`, `hook_event_name`, `tool_name`, `tool_input`, `tool_use_id`, `input`, `models`, `value`, `displayName`, `description`, `supportsEffort`, `supportedEffortLevels`, `commands`, `name`, `hooks`, `PreToolUse`, `matcher`, `hookCallbackIds`, `onFailure`, `block`, `hook_on_failure_supported`, `hooks_applied`, `hookSpecificOutput`, `hookEventName`, `permissionDecision`, `permissionDecisionReason`, `behavior`, `allow`, `deny`, `updatedInput`, `mode`, `default`, `bypassPermissions`, `model`, `settings`, `effortLevel`, `ultracode`, `permission_suggestions`, `blocked_path`, `decision_reason`, `agent_id`, `session_id`, `parent_tool_use_id`, `message`, `content`, `role`, `text`, `thinking`, `id`, `is_error`, `errors`, `event`, `delta`, `content_block`, `text_delta`, `thinking_delta`, `input_json_delta`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_start`, `message_delta`, `message_stop`, `tool_use`, `server_tool_use`, `tool_result`, `compact_metadata`, `pre_tokens`, `post_tokens`, `trigger`, `rate_limit_info`, `rateLimitType`, `utilization`, `resetsAt`, `status`, `stop_reason`, `terminal_reason`, `api_error_status`, `usage`, `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `modelUsage`, `contextWindow`, `query`, `url`, `command`, `file_path`, `path`, `pattern`), with `modelUsage` in `WILDCARD_MAPS`.
- **Canonical `READ_PATHS["claude"]`:** `("control_request/", "control_response/", "in/system/init.session_id", "in/system/compact_boundary.compact_metadata.post_tokens", "in/assistant.parent_tool_use_id", "in/assistant.message.content[]", "in/assistant.message.usage", "in/assistant.error", "in/user.message.content[]", "in/stream_event.event.delta", "in/rate_limit_event.rate_limit_info", "in/result.subtype", "in/result.is_error", "in/result.stop_reason", "in/result.terminal_reason", "in/result.api_error_status", "in/result.session_id", "in/result.modelUsage.*.contextWindow")`.
- **Probe steps:** `CAPABILITIES["claude"] = {"switch", "compact", "search", "fetch", "permission", "permission_settings_isolated"}`; required steps match §23.3 (`handshake`, `reply`, `interrupt_followup`, `models`), with `permission_*` exercising `PreToolUse` (`Read`) and `can_use_tool`. Add `permission_settings_isolated` to `probe.STEPS` (Claude-only; `unsupported` on other providers): first verify live host managed-settings absence (`open()` / `probe` refuses `incompatible: claude_managed_settings` if any OS source or `<profile_dir>/remote-settings.json` exists) and individual-plan `subscriptionType in {"pro", "max"}` via `claude auth status` (`claude_managed_eligible`); next, inside the isolated scratch workspace under `probes/tmp/<run-id>/`, plant `.claude/settings.json` (with a `permissions.allow` rule and a marker-writing hook) and `.mcp.json`, launch with `--setting-sources user --strict-mcp-config` and a `PreToolUse` deny, prompt the real CLI to invoke the tool, and assert the workspace hook never ran and `PreToolUse` blocked the tool; finally, run a managed-hook refusal check inside `probes/tmp/<run-id>/` by planting synthetic scratch `managed-settings.json` and `managed-settings.d/10-hook.json` containing a `PreToolUse` hook, pointing an internal probe/test-only managed-source path seam (never exposed in config or child env) at that scratch dir, and asserting `open()` refuses `incompatible` (`claude_managed_settings`) before launch without logging file contents.
- **Unversioned control wire:** because `control_request` / `control_response` carries no protocol version (`SPIKE_144.md` §4), **any** shape change on any `control_request/` or `control_response/` path (added, removed, retyped, renamed consumed key such as `tool_name`, `tool_input` or `callback_id`, or `unknown_count` delta) is classified `breaking` in `probe.changes()`, blocking rollout until reviewed.

### 22.12 Tests

- **Fake provider (`fake_claude_cli.py`):** stdlib NDJSON script in `connectors/legatus/scripts/` patterned after `fake_probe_provider.py`, supporting `--version`, `auth status` subcommand (configurable `loggedIn`, `authMethod`, `apiProvider`, `subscriptionType`, exit code, timeout, sentinel), `--resume` (same id, rotated id, explicit pre-prompt session rejection via `initialize` error / pre-prompt `result` / startup stderr, vs EOF/timeout/auth/post-prompt failure) and fault injection via env vars (missing `hook_on_failure_supported`, `hooks_applied: false`, slow/hung `interrupt` control response or hung turn, oversized NDJSON line, unknown frame types, multi-call turns, subagent `parent_tool_use_id` frames, error `result` subtypes, `rate_limit_event`, `compact_boundary`, colliding `req_1` / late `result` on closing child) while asserting `--setting-sources user --strict-mcp-config`, no `--bare`, no unexpected `--allow-dangerously-skip-permissions` and no stripped env vars arrive.
- **Cases (`test_legatus_claude.py`, `test_legatus_versions.py`):**
  - config requires `profile_dir` (must be private dir), refuses `--bare`, `--add-dir`, extra args and `CLAUDE_CONFIG_DIR` in `env`, and refuses `profile_dir` overlapping any configured `workspaces` root, session `workspace` or additional directory in **both directions** (equal, `profile_dir` inside workspace, workspace inside `profile_dir`, and symlinked paths resolving inside either); default launch passes `--setting-sources user --strict-mcp-config` and omits `--allow-dangerously-skip-permissions`; opt-in `allow_bypass: true` adds `--allow-dangerously-skip-permissions`; env strips `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE`, `ANTHROPIC_CONFIG_DIR`, `CLAUDECODE`, `CLAUDE_CODE_*` and `DISABLE_AUTO_COMPACT` (case-insensitively) and sets `CLAUDE_CONFIG_DIR`, `DISABLE_UPDATES=1`, `DISABLE_AUTOUPDATER=1`;
  - `<profile_dir>/settings.json` validation rejects `hooks`, `permissions.allow`, `permissions.additionalDirectories`, `apiKeyHelper`, `env`, `enabledPlugins`, `mcpServers`, `statusLine`, unknown credential/helper/command keys, symlinks, invalid JSON and presence of `settings.local.json`/`.mcp.json` as `incompatible` (`claude_settings`);
  - **managed-settings detection (`open()`, `doctor`, `probe`):** presence (or unreadable permissions) of any documented managed source — `managed-settings.json`, `managed-settings.d/`, `managed-mcp.json`, macOS `com.anthropic.claudecode` plist/preferences domain, Windows `HKLM`/`HKCU` `SOFTWARE\Policies\ClaudeCode` registry keys (mocked on non-Windows), and `<profile_dir>/remote-settings.json` — refuses `open()`, `doctor` and `probe` as `incompatible` (`claude_managed_settings`) with zero content leakage, plus the managed-hook refusal case in `permission_settings_isolated`;
  - **`claude auth status` & plan-eligibility pre-dispatch check:** accepts `loggedIn: true`, `authMethod: "claude.ai"`, `apiProvider: "firstParty"` with `subscriptionType: "max"` (and `"pro"`) when the cache is absent, and refuses `api_key`, `bedrock`/`vertex`, `loggedIn: false`, non-zero exit, timeout or malformed JSON with `auth_required`; when authenticated on first-party `claude.ai`, `subscriptionType` `"team"`, `"enterprise"`, unknown or missing is refused before spawn on every `open()`, `doctor` and `probe` as `incompatible` (`claude_managed_eligible`, §23.6 latch, fixed diagnostic with zero raw output leaked), while `<profile_dir>/remote-settings.json` remains refused as `claude_managed_settings` (**note:** startup and post-initialization server-managed delivery cannot happen for an ineligible individual account, which is why Legatus refuses eligible accounts up front instead of attempting to detect diskless delivery);
  - wire enforces 8 MiB line cap, skips and counts unknown frames, times out hung `control_request`, replies `subtype: "error"` to unknown inbound control subtypes, and marks `connection.closed` on EOF while waking waiters;
  - turns end once on `result`; `cancel()` enforces one shared 10 s `CANCEL_GRACE` deadline across both `control_request("interrupt")` + `result` (never 30 s + 10 s), kills and restarts child when exceeded, and maps all error table rows to fixed `error_kind` replies;
  - **late-response isolation across replacement connections:** a late `control_response` (`req_1`), late `result` or late `rate_limit_event` from a superseded connection never resolves the new connection's `req_1`, never rebinds quota and produces **exactly one** terminal outcome per turn;
  - **connection-pinned quota identity:** switching `profile_dir` from identity A to B while A's child is still running never attributes A's `rate_limit_event` to B;
  - **mandatory hooks & `profile_dir` protection across tiers:** missing/false `hook_on_failure_supported` or `hooks_applied: false` refuses `open()` as `incompatible` (`claude_hooks`) for all 5 tiers; default mode (`allow_bypass: false`) never sends `bypassPermissions` and lets `allow_all`/`full_access` allow via `PreToolUse` + `can_use_tool`; `PreToolUse` is the sole hook and gates `Read`, `Glob`, `Grep` and subagents (`parent_tool_use_id != null`); `AskUserQuestion` and `ExitPlanMode` are denied across all tiers with the fixed `lyra-questions` message; under `workspace_write`, an admitted in-workspace edit succeeds while any edit (or non-read path tool) trying to install a hook into `<profile_dir>/settings.json` directly, via `..` traversal or via a workspace symlink resolving to `profile_dir` is denied by policy (second layer also blocks write tools targeting `profile_dir` under `allow_all` when `allow_bypass: false`), and `Bash` (`execute`) is denied under `workspace_write`; **opt-in carry-over test (`allow_bypass: true`):** a guest turn immediately after an owner's `allow_all` turn resets out of `bypassPermissions` and is still gated (and a failed mode reset closes the child);
  - `initialize.models` catalog (including models without effort levels), `set_model`, `apply_flag_settings` preserving sibling flags (`ultracode: true`), and §20 reconnect restore;
  - compaction advertised only when `compact` is in `initialize.commands`, `"/compact"` requires `compact_boundary` then `result`, **3-call turn test** verifies `context_pct` uses the 3rd top-level `assistant` `message.usage` (ignoring summed `result.usage` and subagent usage), uses `post_tokens` after compaction, and makes zero `get_context_usage` calls;
  - subagent frames (`parent_tool_use_id != null`) nest under the parent step with identical redaction and guest coarse rules without overwriting main-turn final reply; `WebSearch` (`input.query`) and `WebFetch` (`input.url`) pass through `websteps.py` redaction and guest coarse fallback;
  - **resume-rejection rules:** `--resume <session_id>` round-trip and rotated `session_id` adoption without restart; only explicit pre-prompt resume rejection clears `session_id` and reopens fresh, whereas EOF, timeout, `auth_required`, `incompatible` and any post-prompt failure keep `session_id` and never replay a prompt;
  - **sanitized diagnostics & sentinel leak tests:** distinctive sentinels placed in `result.errors`, `control_response.error`, `claude auth status` output, `settings.json`, managed-settings sources, `.claude.json` and **child stderr** appear in zero persistent sinks (Legatus logs, per-session log files, `status.json`, `doctor`, session files, Lyra replies or probe runs/snapshots/artifacts/stdout/stderr), and a noisy stderr stream is drained continuously without blocking the child;
  - **§22.11 probe shape tests:** canonical paths per frame/subtype, renaming `tool_name` / `tool_input` / `callback_id` / `post_tokens` or retyping/malforming fields yields a `breaking` diff (never an identical shape), `version_cmd`, `claude-stream-json`, `claude_field:<path>` refusal, `permission_settings_isolated` probe step, and any `control_request/`/`control_response/` shape change classed `breaking`.

### 22.13 Host-setup mode (single-user host, Task #193)

Opt-in mode for an Owner running `kind: "claude"` sessions on their own single-user host using their existing Claude.ai Pro/Max login and `~/.claude` setup (same default `settingSources: ["user", "project", "local"]` and MCP loading as T3 Code, without `CLAUDE_CONFIG_DIR`; Owner-approved 2026-12-06). The existing `profile_dir` mode (§22.1–§22.12) stays completely unchanged. No server or database changes; inert until a host config selects `"profile": "host"`.

- **Config (`config.py`):**
  - **Exclusive profile selector:** a `kind: "claude"` provider/session entry takes **exactly one** of `"profile_dir"` (existing isolated mode, §22.2) or `"profile": "host"` (new host-setup mode). Specifying both (on the provider, on the session, or split across provider and session), specifying neither, or setting `"profile"` to any value other than `"host"` is refused at config load.
  - **Account-owner operational gate:** host mode is strictly for a host whose OS account belongs to the C4 account owner; turning it on requires that account owner's approval (given for the Owner's Claude Code host).
  - **Existing Claude config guards preserved:** single-element `command: [<claude binary>]`, no extra provider/session `args`, no `--bare`, no `additional_dirs`/`additional_directories`/`extra_dirs`/`permissions` overrides, and no explicit `CLAUDE_CONFIG_DIR` in provider or session `env`. Explicit `profile_arg` or `profile_env` is refused in host mode (normalized to `profile: "host"`, `profile_dir: None`, `profile_arg: None`, `profile_env: None`).
  - **Teammate-turn policy ceiling (`claude_host_teammate_policy`) and `teammate_unrestricted` opt-in (#11521):** by default, in host mode effective `teammate_policy` (session override or host `teammate_policy`, whose default is `allow_all`) must be `read_only`, `deny_all`, or `workspace_write`. Effective `allow_all` or `full_access` for teammate turns — including omitting `teammate_policy` and inheriting the `allow_all` default — is **refused at config load** (`claude_host_teammate_policy`). This refusal is lifted **only** when the session, provider, or host explicitly sets `"teammate_unrestricted": true` (optional boolean, default `false`; non-boolean values refused at config load) **and** the effective teammate policy is `allow_all` or `full_access` (guarding against the accidental `allow_all` default). Setting `"teammate_unrestricted": true` with `workspace_write`, `read_only`, or `deny_all` changes nothing — all host-mode limits still apply. When lifted (`teammate_unrestricted: true` and effective teammate turn policy `allow_all` or `full_access`), teammate turns behave like Owner turns (no host-mode write protection, no read allow-list, and no tool-class denials); **accepted risk & rollout gate:** a teammate request runs as the owner's OS user and can execute shell commands, use the owner's claude.ai connectors, read every Legatus session's Lyra token and the link connectors' tokens (and thus act as any local agent), read the owner's SSH keys, edit `host.json` (defeating §12's local-only authority rule), and rewrite `~/.claude` and instruction files (hooks included), affecting the owner's own sessions — enabling `"teammate_unrestricted": true` for a C4 seat is a §22.1 rollout gate requiring the account owner's informed OK in the terminal at cutover. Owner-turn policy follows the existing owner-turn rule (`permission_policy`). Guests are unchanged (`deny_all`, §13.12). `AskUserQuestion` and `ExitPlanMode` remain always denied, and the mandatory `PreToolUse` hook and §3 settings-key refusals (`claude_settings`) still apply.
  - **Cloud-synced workspaces in host mode (override of §13.6, `config.py`, `manage.py`):** because host mode stores attachments in the non-synced Legatus state directory and writes zero Legatus config, state, or credentials into `<workspace>`, `config.validate()` resolves session `workspace` paths via `config.workspace_path()` (`Path(...).expanduser().resolve(strict=True)`, plus the `~`/`.claude` disjointness check below for host mode), and `manage.py` (`add`/`adopt` and `remove --purge`) likewise permits owner-selected cloud-synced workspaces across all provider kinds (generalized in Task #226). `config.local_path()` stays strictly enforced on `host.json`, `LYRA_LEGATUS_STATE_DIR` (including host-mode `attachments/`), `profile_dir`, additional directories, and default auto-created workspaces (`~/legatus/<handle>`).
  - **Workspace disjointness (realpath, both directions, as in §22.2):** resolve the OS user's home directory (`home = Path.home().resolve()`; invoke `Path.home()` inside `config.validate()` **only** when at least one session uses `profile: "host"`, so existing non-host paths stay unaffected under a broken `HOME`; fail closed at config load if home cannot be determined or is not an existing directory), and check both lexical paths under `home` and realpaths of `~/.claude` and `~/.claude.json`. Across **every** configured workspace root (`cfg["workspaces"]`), **every** configured session `workspace`, and **any** configured additional directory (each resolved via `resolve(strict=True)`):
    - none may equal or contain `home` (`d == home or home.is_relative_to(d)`); a workspace strictly beneath `home` (e.g., `~/projects/repo`) is allowed provided it satisfies the `.claude` checks below;
    - none may equal, contain, or sit inside `~/.claude` or `~/.claude.json` in either direction (`d == p or p.is_relative_to(d) or d.is_relative_to(p)`), including through symlinks.
  - **Shared-workspace opt-in (`shared_workspace`):** optional boolean on a host-mode provider or session entry (default `false`; non-boolean values, or `"shared_workspace": true` outside host mode, are refused at config load). When `false`, first `open()` enforces the dedicated-workspace check (`claude_host_workspace`, §4c below). When `true`, a workspace the CLI already knows (such as the owner's own project folder) is allowed, with the accepted exposure documented below.
  - **Session identity & live profile status:** `session.identity` and `host.py`'s `inspect` IPC reply `profile` encode `"host"` (matching `health.profile_check`, which verifies live `profile == "host"` without calling `is_dir()` on `"host"`), so switching a session between `profile_dir` and `profile: "host"` triggers a clean provider reconnect.

- **Launch and environment (host mode):**
  - **Exact child argv:** same as §22.2 **without** `--setting-sources user` and **without** `--strict-mcp-config`, so CLI defaults load `user`, `project`, and `local` settings plus MCP:
    `[command[0], "--output-format", "stream-json", "--input-format", "stream-json", "--verbose", "--include-partial-messages", "--permission-prompt-tool", "stdio"]`, plus `["--allow-dangerously-skip-permissions"]` **only** when `allow_bypass: true` (§22.5; reachable only on `allow_all`/`full_access` turns — Owner turns, or unrestricted teammate turns when `teammate_unrestricted: true` and effective turn policy is `allow_all`/`full_access` — and always reset to `"default"` in `finally`), plus `["--resume", session_id]` on reconnect (§22.9). `--bare` is still never passed.
  - **Child environment (`provider_environment`):** do **not** set `CLAUDE_CONFIG_DIR`, and **strip** any inherited `CLAUDE_CONFIG_DIR` (case-insensitively on Windows), so the CLI uses the OS user's default `~/.claude`, `~/.claude.json`, and keychain login (verified on host: `claude auth status` reports `loggedIn: true` with `max` when unset, and `loggedIn: false` when explicitly set to `~/.claude`). Keep the existing §22.2 strip list (`RESERVED_ENV` with `LYRA_LINK_STATE_DIR` re-injected for the session CLI root, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE`, `ANTHROPIC_CONFIG_DIR`, `CLAUDECODE`, all inherited `CLAUDE_CODE_*`, and `DISABLE_AUTO_COMPACT`), and force `DISABLE_UPDATES=1` and `DISABLE_AUTOUPDATER=1`. Do **not** set `CLAUDE_CODE_DISABLE_AUTO_MEMORY` — the dedicated-workspace check below isolates owner project memory while letting the agent keep its own auto-memory.
  - **Auth & plan-eligibility gate (`verify_claude_auth`):** unchanged from §22.2 (`loggedIn is True`, `authMethod == "claude.ai"`, `apiProvider == "firstParty"`, `subscriptionType in {"pro", "max"}`; refusals remain `auth_required` and `incompatible: claude_managed_eligible`), run with the host-mode child environment.
  - **Managed-settings detection (`check_managed_settings`):** unchanged from §22.2 and still refuses as `incompatible` (`claude_managed_settings`, §23.6 latch; fixed diagnostic naming only the source class, never contents or values), checking `~/.claude/remote-settings.json` instead of `<profile_dir>/remote-settings.json` alongside all OS managed-settings sources.
  - **Host-mode `open()` preflight order:** before spawning the CLI child, execute strictly in order: (1) `validate_host_settings(workspace)` (`claude_settings`), (2) `check_managed_settings` (`claude_managed_settings`), (3) `check_host_workspace_fresh(workspace)` when `shared_workspace` is `false` and the workspace is not already claimed/saved (`claude_host_workspace`), and (4) `verify_claude_auth` (`auth_required` / `claude_managed_eligible`).

- **Settings validation (host mode, at `open()`, `doctor`, and `probe`):**
  - **Files validated:** `~/.claude/settings.json`, `<workspace>/.claude/settings.json`, and `<workspace>/.claude/settings.local.json`. For each file, absence is valid; check `os.lstat(<workspace>/.claude)` first (refusing if present and a symlink or non-directory), and for each file check `os.lstat` and `stat.S_ISREG` before opening (no FIFO hang), refusing symlinks (including dangling symlinks), non-regular files, unreadable files, or non-object JSON as `incompatible` (`claude_settings`, §23.6 latch; fixed diagnostic only — never log file contents or values). Normal user/project file modes (e.g., `0644`) are allowed in host mode.
  - **Allowed keys:** `hooks`, `statusLine`, `permissions`, `enabledPlugins`, `mcpServers`, and every other key except the refused keys below (the owner's trusted host/project configuration).
  - **Refused keys (`claude_settings`, dedicated host-mode recursive predicate across nested dicts and lists, case-insensitive):** `apiKeyHelper`, `awsAuthRefresh`, `awsCredentialExport`, `otelHeadersHelper`, `env`, and any key matching `*credential*` or `*token*` (can switch billing or inject credentials). Do **not** reuse `profile_dir`'s `_contains_disallowed_key` (`*command`/`*helper`/`*auth*`/`*key*`), which would falsely reject valid `hooks` `"command"` keys.
  - **Mandatory `PreToolUse` hook & owner-hook trust boundary:** Legatus's own `PreToolUse` hook stays mandatory on every tier (`onFailure: "block"`, §22.5, refusing `incompatible: claude_hooks` if unsupported or unapplied). **Accepted trade-off:** because host mode loads the owner's user, project, and local settings, the owner's own hooks can rewrite tool inputs (`updatedInput`) or approve tool calls and thereby override Legatus limits; this is accepted because only the owner can write those files (non-Owner writes are blocked below).

- **Write protection (host mode, enforced in `policy.py`, `PreToolUse`, and `can_use_tool`):**
  - **Owner-turn & unrestricted-teammate attribution:** host-mode write and read limits are lifted (`unrestricted_turn = True`) **only** when either:
    1. the authenticated Lyra message that started the turn has `from.kind == "owner"` (`msg["sender"]["kind"] == "owner"`), never from text inside a message body; or
    2. the authenticated message has `from.kind == "agent"`, `"teammate_unrestricted": true` is configured, **and** the turn's effective policy from `turn_policy()` is `allow_all` or `full_access` (note: under `permission_policy: "full_access"`, `session.turn_policy()` caps `agent` at `workspace_write` unless `full_access_senders` includes `"agent"` and `teammate_policy == "full_access"`, whereas `permission_policy: "allow_all"` + `teammate_policy: "allow_all"` + `teammate_unrestricted: true` grants effective `"allow_all"`).
    All other turns — bounded teammate turns (`workspace_write`, `read_only`, `deny_all`, even if `teammate_unrestricted: true`), `guest` turns (`deny_all`, §13.12), unknown sender kinds, and internal recovery/triage prompts — run with `unrestricted_turn = False` (fail-closed default, explicitly reset to `False` **before** `EMPTY_REPLY_RECOVERY_PROMPT` and in `finally`; `restart_provider()` refreshes all host-mode adapter fields `host_mode`, `shared_workspace`, `attachments_dir`, `protected_dirs`, `allow_bypass`, and `teammate_unrestricted`).
  - **Protected targets on restricted non-Owner turns (`unrestricted_turn == False`, all host-mode workspaces):** deny any edit, delete, or move (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`, or any non-read tool carrying a path parameter) whose target is:
    - `~/.claude` or anything under it;
    - the file `~/.claude.json`;
    - any path inside `<workspace>` that has a `.claude` component at **any** depth (e.g., `<workspace>/.claude/...`, `<workspace>/sub/.claude/settings.json`);
    - any `.mcp.json` at **any** depth inside `<workspace>` (e.g., `<workspace>/.mcp.json`, `<workspace>/sub/x/.mcp.json`);
    - any `CLAUDE.md` or `CLAUDE.local.md` at **any** depth inside `<workspace>` (e.g., `<workspace>/CLAUDE.md`, `<workspace>/sub/CLAUDE.md`, `<workspace>/sub/CLAUDE.local.md`).
    In a shared workspace these files steer the owner's own sessions, so restricted non-Owner turns must not rewrite them.
  - **File, directory, and recursive workspace-path matching (`policy.py`):** extend `protected_dirs` in `_targets_protected_dir` to accept **files** (`target == p`) as well as directories (`target.is_relative_to(p)`), including both lexical paths under resolved base dirs and realpath-resolved protected entries, fix `_targets_protected_dir`'s empty-`paths` fallthrough so missing `paths` fails closed (`if not paths: return kind in ('edit', 'delete', 'move')`), and add recursive workspace protected-component/filename matching (`.claude` path component; `.mcp.json`, `CLAUDE.md`, `CLAUDE.local.md` filenames — matched **case-insensitively** against both the workspace-relative normalized lexical path and the realpath-resolved target so case-insensitive macOS/Windows filesystems and symlinks cannot bypass it). Extract all candidate paths from `locations` and `_PATH_KEYS` (including `file_path`, `notebook_path`, `path`, and any nested path keys in `MultiEdit` `edits` items), expand `~`, resolve relative paths against `<workspace>`, resolve `..` and symlinks through realpath, and fail closed on missing paths for `edit`/`delete`/`move` or on any unresolvable path.
  - **Owner and unrestricted-teammate turns (`unrestricted_turn == True`):** host-mode write protection is not added; writes follow the turn's effective policy (`permission_policy` for Owner, `allow_all`/`full_access` for unrestricted teammates). If such a turn writes a refused key into any validated settings file, the next `open()` (and `doctor`/`probe`) still refuses with `claude_settings` (intended: the Owner removes it).

- **Read limits on non-Owner turns (host mode, fail-closed allow-list in `policy.py`, `PreToolUse`, and `can_use_tool`):**
  - **Rationale:** prevents non-Owner turns from reading the owner's transcripts and memory (`~/.claude/projects/`), `~/.claude.json`, SSH keys, or local token stores of link connectors and other tools, using a fail-closed **read allow-list** (in the §18.5 spirit) rather than a deny-list.
  - **Allowed read roots on restricted non-Owner turns (`unrestricted_turn == False`):**
    - `<workspace>` (realpath);
    - read-only access to `~/.claude/skills`, `~/.claude/agents`, `~/.claude/commands`, and `~/.claude/plugins` (realpath), so installed skills and plugins keep working;
    - read-only access to this session's own `<legatus-state>/sessions/<handle>/attachments` (realpath — strictly this session's `attachments/` subdirectory **only**, never the parent session state directory holding `credentials.json`, `claude-session.json`, or `ledger.json`, and never any sibling session's attachment directory), so teammate turns can read board attachments delivered outside the workspace.
  - **Enforced tools (`Read`, `Glob`, `Grep`, `NotebookRead`):** map `NotebookRead` to `"read"` in `TOOL_MAP` alongside `Read`, `Glob`, and `Grep` (extracting `file_path`, `notebook_path`, `path`, and `_PATH_KEYS`, and passing `tool_name` from `claude.py:_tool_descriptor` into `policy.permission_choice`). Through the mandatory `PreToolUse` hook (and `can_use_tool`), every local read tool (`kind == "read"`) on a restricted non-Owner turn is allowed only if every resolved target path satisfies `target == root or target.is_relative_to(root)` for an allowed read root:
    - only `Glob` and `Grep` with omitted `path` (or `path: null`) count as `<workspace>` (empty string `""` or non-string `path` fails closed);
    - for `Glob`, also validate `pattern` so an absolute path, leading `/`/`\`, UNC path, `~` prefix, drive letter, `..` traversal segment, or brace-expansion escape (e.g., `{/etc,a}`, `{..,a}`) cannot escape the base directory (while keeping `Grep` regex `pattern` unrestricted);
    - `Read`, `NotebookRead`, and any other `read` tool with a missing, empty, or non-string path fail closed;
    - relative paths (against `<workspace>`), `~`, `..`, and symlinks resolve through realpath first and fail closed on any unresolvable path or any symlink pointing outside the allow-list.
  - **Dedicated workspace, `shared_workspace` opt-in, and CLI-injected context (`claude_host_workspace`, §4c):** by default (`shared_workspace: false`), host mode requires a **dedicated workspace** so the owner's interactive project auto-memory never loads into a teammate turn while the agent keeps its own auto-memory. Persist `"host_workspace_claimed": true` alongside `identity` in `claude-session.json` as soon as a fresh host-mode `open()` passes `claude_host_workspace` and completes `initialize` (even before `system:init` delivers a `session_id` on turn 1); preserve `host_workspace_claimed: true` across `resume_cleared` when `"id"` is popped (`session.py`), and invalidate it whenever `identity` changes (e.g., switching to a different workspace). When `shared_workspace` is `false`, enforce `claude_host_workspace` at `open()` (and in `doctor`) **only** when neither a saved `id` nor `host_workspace_claimed: true` exists for the current host-mode `identity`, refusing as `incompatible` (`claude_host_workspace`, §23.6 latch; fixed diagnostic token only — compare paths only, never log paths, keys, slugs, or `~/.claude.json` contents) if the CLI already knows the workspace:
    - the workspace path (its raw path, its realpath, or its git toplevel / main worktree root when inside a git repo or worktree, matching Claude CLI's auto-memory root lookup), or any parent or child of it, is a key in `~/.claude.json` `projects` (fail closed if `~/.claude.json` exists and is a symlink, unreadable, invalid JSON, or has a non-object `projects` field);
    - or `~/.claude/projects` itself is a symlink or unreadable (`OSError` other than `FileNotFoundError`), or `~/.claude/projects/<slug>/` exists for the workspace path, its realpath, or its git/main-worktree root (using Claude CLI `2.1.196`'s exact slug derivation: `re.sub(r"[^a-zA-Z0-9]", "-", path)`, plus the `200`-char prefix + base36 signed-int32 hash / prefix match when longer than 200 chars).
    Later opens once a saved `id` or `host_workspace_claimed: true` exists for the current host-mode `identity` skip this check, preventing self-lockout on pre-first-turn reconnects or `resume_cleared`; switching a handle to a different workspace changes `identity` and runs the check again. Setting **`"shared_workspace": true`** explicitly opts into running in a workspace the CLI already knows (such as the owner's own project folder), skipping `claude_host_workspace`; **accepted exposure:** the owner's project auto-memory index loads into every turn (including teammate turns), and on teammate turns under `workspace_write` the whole workspace can be read and edited (except the owner-only `.claude`, `.mcp.json`, `CLAUDE.md`, and `CLAUDE.local.md` paths protected above). In all host-mode workspaces, user `~/.claude/CLAUDE.md`, if present (along with project/local `CLAUDE.md` files), is injected by the CLI into every turn — teammate turns included — with no tool call, so the owner keeps secrets out of it.
  - **Non-file and internal tools on non-Owner turns (`workspace_write`, `read_only`, `deny_all`):**
    - `mcp__*` (including claude.ai Max connectors `mcp__claude_ai_*`, plugin MCP tools) and any other unknown tool outside `TOOL_MAP`: classified as `kind: "other"` (not in `READ_ONLY`), **denied** under `workspace_write`, `read_only`, and `deny_all`;
    - `WebSearch`: classified as `kind: "search"` (`READ_ONLY`, §17.9 / §22.8 redaction), **allowed** under `workspace_write` and `read_only`, **denied** under `deny_all`;
    - `WebFetch`: classified as `kind: "fetch"` (not in `READ_ONLY`), **denied** under `workspace_write`, `read_only`, and `deny_all` (same as `profile_dir` mode);
    - `Skill`, `Task`, `Agent`, `TodoWrite`, and `ToolSearch`: classified as `kind: "think"` (internal tools in `READ_ONLY`), **allowed** under `workspace_write` and `read_only` (and **denied** under `deny_all`) across **both** `profile_dir` mode and host mode (fixing `#144`'s `other` fallback in §22.8); every tool call they lead to goes through the same `PreToolUse` hook (§22.8);
    - `AskUserQuestion` and `ExitPlanMode`: always **denied** across all 5 tiers (§22.5);
    - `Bash`: classified as `kind: "execute"`, **denied** under `workspace_write`, `read_only`, and `deny_all`.
    Owner turns follow `permission_policy`; unrestricted teammate turns (`teammate_unrestricted: true` with effective `allow_all`/`full_access`) get none of the host-mode teammate limits (behaving like Owner turns, while `AskUserQuestion`/`ExitPlanMode`, the mandatory `PreToolUse` hook, and §3 settings-key refusals still apply). Guests stay `deny_all` (§13.12).

- **Account, quota, resume, and attachments (host mode):**
  - **Account & pool key:** **both** `ClaudeSession` (`open()` / `usage_for_checkin()`) **and** `quota.local_identity(cfg)` (used by `pool.py` and `QuotaCache`) pass `""` (not `None`) to `anthropic_identity` / `lyralib.account._detect_anthropic` when `kind == "claude"` and `profile == "host"`, so `Path.home() / ".claude.json"` is read unconditionally even when the parent process has `CLAUDE_CONFIG_DIR` set (zero changes to `lyra-link`). The pool key is that account, intentionally shared with the owner's interactive sessions. Connection-pinned `connection_identity` and privacy sanitization follow §22.10 unchanged.
  - **Transcripts & resume:** transcripts live under the default `~/.claude/projects/`; `sessions/<handle>/claude-session.json` and `--resume <session_id>` (including pre-prompt resume-rejection vs non-rejection rules) follow §22.9 unchanged.
  - **Attachments outside workspace (`attachments.py`, `session.py`, `probe.py`, `local_tools.py`, #11505 / Task #227 Item 5):** so board attachments never land inside a shared or cloud-synced workspace (§13.8), host mode **and** any cloud-synced workspace (`config.is_synced_path()` across `acp`, `codex`, `claude`, and `openai_local`) store verified attachments under `<legatus-state>/sessions/<handle>/attachments/<mid>/<aid>.<ext>` (owner-only `0o700` / Windows private ACL, refusing symlinks/reparse points via `redirected()`), do **not** create `<workspace>/.lyra/` and do **not** modify `<workspace>/.git/info/exclude`, prune files older than `MAX_AGE` (7 days) inside `<legatus-state>/sessions/<handle>/attachments/` only, emit resolved absolute attachment paths in `Attachments:` (outside-workspace progress redaction via `events.relative_target` remains active), and pass read-only `attachments_dir` to `ClaudeSession` and `OpenAILocalSession` (keeping `credentials.json` and writes protected). Non-synced `profile_dir`, ACP, and Codex sessions keep `<workspace>/.lyra/attachments/` unchanged.

- **Doctor, probe, and tests (host mode):**
  - **`doctor` & `probe`:** `doctor_preflight` and `probe` preflight run host settings validation, managed-settings detection (`~/.claude/remote-settings.json` plus OS sources), and host-env `verify_claude_auth` (and `doctor` runs `claude_host_workspace` when `shared_workspace` is `false` and neither a saved `id` nor `host_workspace_claimed: true` exists in `claude-session.json` for the handle's current host-mode identity); `health.profile_check` matches `host.py` `inspect` IPC `profile == "host"`. Because host mode intentionally loads project `.claude/settings.json` and earlier probe turns run on the main scratch workspace, host-mode `probe` step `permission_settings_isolated` runs its refusal checks against fresh scratch sub-workspaces (or with `shared_workspace=True`) so they assert the exact refusal tokens instead of tripping `claude_host_workspace`, verifying (i) `PreToolUse` blocks a denied `Read` under `deny_all`, (ii) a scratch `<sub-ws>/.claude/settings.json` with a refused key (`apiKeyHelper` / `env`) refuses `open()` with `claude_settings` without logging contents, and (iii) synthetic scratch managed settings refuse `open()` with `claude_managed_settings` without logging contents. Existing `profile_dir`-mode `permission_settings_isolated` stays unchanged.
  - **Tests (fake CLI, stdlib-only, POSIX and Windows fixtures, fake home directory setting both `HOME` and `USERPROFILE` — never touch real `~/.claude`):**
    - *Config:* `profile_dir` and `profile: "host"` both set, neither set, or invalid `profile` refused; non-boolean `shared_workspace`, or `shared_workspace: true` outside host mode, refused; non-boolean `teammate_unrestricted` refused; host mode with teammate `allow_all` or `full_access` (including omitted `teammate_policy` default) refused (`claude_host_teammate_policy`) when `teammate_unrestricted` is absent/`false`, and accepted when `teammate_unrestricted: true`; workspace/root/additional-dir overlaps with `~`, `~/.claude`, or `~/.claude.json` refused in both directions including symlinks, while a normal subdirectory beneath `~` (e.g., `~/projects/repo`) is accepted; a host-mode workspace under a simulated cloud-synced path (`Dropbox`/`CloudStorage`) is accepted by `config.validate()` and `manage.py`, while `LYRA_LEGATUS_STATE_DIR` and `profile_dir`-mode synced workspaces stay refused.
    - *Launch, env & dedicated/shared workspace:* host-mode argv omits `--setting-sources` and `--strict-mcp-config` (never `--bare`); child env omits `CLAUDE_CONFIG_DIR` even when inherited from the parent, applies the §22.2 strip list (including stripping all `CLAUDE_CODE_*` and leaving auto-memory enabled for the agent), sets `DISABLE_UPDATES=1` and `DISABLE_AUTOUPDATER=1`, and strips `DISABLE_AUTO_COMPACT`; `~/.claude/remote-settings.json` is refused (`claude_managed_settings`); **both** `quota.local_identity(cfg)` and `ClaudeSession` `connection_identity` read fake `~/.claude.json` even when parent `CLAUDE_CONFIG_DIR` is set; a first `open()` (unclaimed, `shared_workspace: false`) on a workspace whose path, parent, child, or git/worktree root is in fake `~/.claude.json` `projects`, or with an existing `~/.claude/projects/<slug>/` or symlinked/unreadable `~/.claude/projects`, is refused with `claude_host_workspace` (zero path or file-content leakage), while the same workspace is allowed when `shared_workspace: true` is set, on pre-first-turn reconnect / `resume_cleared` while `host_workspace_claimed: true` holds for that `identity`, or on reopen with a saved session (`claude-session.json` / `resume_id`) — and changing workspace invalidates `host_workspace_claimed` and re-runs the check.
    - *Settings:* `hooks`, `statusLine`, `enabledPlugins`, `permissions`, and `mcpServers` are accepted across `~/.claude/settings.json`, `<ws>/.claude/settings.json`, and `<ws>/.claude/settings.local.json` (absent files accepted); `apiKeyHelper`, `awsAuthRefresh`, `awsCredentialExport`, `otelHeadersHelper`, `env`, and `*credential*`/`*token*` keys are refused (`claude_settings`, zero sentinel leakage) in user, project, and local files; symlinked settings files (or symlinked `<ws>/.claude`) and invalid JSON are refused.
    - *Write protection:* on teammate turns (all host-mode workspaces), `Edit`/`Write`/`MultiEdit`/`NotebookEdit` targeting `~/.claude/x`, `~/.claude.json`, `<ws>/.claude/settings.json`, `<ws>/.claude/skills/a/SKILL.md`, `<ws>/.mcp.json`, `<ws>/CLAUDE.md`, `<ws>/CLAUDE.local.md`, `sub/CLAUDE.md`, `sub/CLAUDE.local.md`, `sub/.claude/settings.json`, and `sub/x/.mcp.json` are denied (including case-variants, relative, `..`, symlink paths, `MultiEdit`, and `NotebookEdit` path keys), while a normal `sub/notes.md` edit is allowed; `execute` and MCP/non-read tools remain denied under `workspace_write`; all of those writes succeed on Owner turns (`sender.kind == "owner"`), and quoted Owner text inside a message never promotes a turn; an Owner write adding a refused key causes the next `open()` to refuse with `claude_settings`.
    - *Read allow-list & non-file/internal tools:* on teammate turns (and subagents), `Read`/`Glob`/`Grep`/`NotebookRead` targeting `~/.claude/projects/x.jsonl`, `~/.claude.json`, `~/.ssh/id_x`, the `lyra-link` state dir, and `/etc/hosts` are denied (including relative, `..`, symlink paths, `Glob`/`Grep` with outside `path`, and escaping `Glob` `pattern`); reads of `<workspace>` (including `Glob`/`Grep` with no `path`) and `~/.claude/skills/a/SKILL.md` (and `agents`/`commands`/`plugins`) succeed; on teammate turns under `workspace_write`, `mcp__claude_ai_Gmail__search` and unknown `mcp__x__y` are denied (`other`), `WebFetch` to `https://example.com` is denied (`fetch`), `WebSearch` is allowed (`search`), and `Skill` (along with `Task`, `Agent`, `TodoWrite`, and `ToolSearch`) is allowed (`think`, in **both** host mode and `profile_dir` mode, while denied under `deny_all` and with downstream tool calls still gated by `PreToolUse`); `AskUserQuestion` and `ExitPlanMode` remain denied across all tiers; outside reads, `mcp__*`, and `WebFetch` follow owner-turn policy on Owner turns; guests stay `deny_all` (§13.12).
    - *Attachments (host mode):* startup preparation does not create `<workspace>/.lyra/` or edit `<workspace>/.git/info/exclude`; `attachments.receive` stores verified attachments under `<legatus-state>/sessions/<handle>/attachments/<mid>/` and returns absolute paths outside `<workspace>`; on a teammate turn, `Read` of a delivered attachment under this session's `<legatus-state>/sessions/<handle>/attachments/` is allowed while `Read` of a sibling session's `<legatus-state>/sessions/<other-handle>/attachments/...`, `../credentials.json`, or `<legatus-state>/sessions/<handle>/credentials.json` (and any `Edit`/`Write` under `attachments/`) is denied; existing `profile_dir`-mode `<workspace>/.lyra/attachments/` behavior stays unchanged.
    - *Teammate unrestricted opt-in (#11521):* `teammate_unrestricted` absent with `allow_all` is refused (`claude_host_teammate_policy`); `teammate_unrestricted: true` with `workspace_write` keeps all host-mode write protection, read allow-list, and tool-class denials active (the flag alone changes nothing); `teammate_unrestricted: true` with `allow_all` allows teammate writes to `~/.claude/x` and `sub/CLAUDE.md`, reads of `~/.claude/projects/x`, `Bash`, `WebFetch`, and `mcp__claude_ai_*`, while `AskUserQuestion`/`ExitPlanMode` remain denied, `PreToolUse` stays mandatory, §3 settings-key refusal still applies, and a guest turn on the same session stays denied (`deny_all`, §13.12).
    - *Regression & gate:* host-mode `doctor`/`probe` checks pass against a fake home; all existing `profile_dir`-mode tests pass unchanged; all three suites (server, Legatus, lyra-link) pass with stdlib Python, a broken `HOME`, and `umask 022`, plus `scripts/public_audit.py` clean.

## 23. Provider versions (Owner #9887)

A provider release can rename a field, move a value or change a protocol (Grok 1.0.104 sends its search query only on the completed update, #9880). §21 (compaction, Task #126) and §22 (Claude Code, Task #144) are kept in their own tasks. Revisions 2 and 3 answer John's contract reviews (#9924, #9932).

### 23.1 Record and show

- **Source per provider.** At every child start, Legatus records the installed version from the first source that applies:
  - ACP (agy, Grok): `agentInfo.version` in the `initialize` reply, when present;
  - Codex: the version in `initialize.userAgent` (already parsed by §12, `/x.y.z...`);
  - Claude Code (§22): `version_cmd` (default `[command[0], "--version"]`);
  - otherwise the provider entry's `version_cmd`, an argv run without a shell, with a 10 s timeout, the session's environment and the workspace as cwd. Only the matched token is kept; the rest of the output is discarded.
- **Default `version_cmd`** is `[command[0], "--version"]`. When `command[0]` is an interpreter or launcher (`node`, `bun`, `deno`, `npx`, `python`, `python3`, `py`, `uv`, `uvx`), there is no default: without an explicit `version_cmd` the version is `unknown` and `doctor` warns, so `node cli.js` never reports Node's version.
- **Parsing.** The first match of `\d+\.\d+(\.\d+)?([-+][0-9A-Za-z.+-]*)?` in the first 4 KB of standard output. For example:
  - `agy 1.5.25` gives `1.5.25`;
  - `codex-cli 0.171.0-alpha.13.2` gives `0.171.0-alpha.13.2`;
  - `grok 1.0.104 (build 3f2a)` gives `1.0.104`;
  - `Welcome back!`, empty output, a timeout or a non-zero exit gives `unknown`.
- **`status.json`** gains `provider_version`, `version_source` (`agentInfo`, `userAgent`, `package`, `version_cmd` or `unknown`) and `protocol`. `protocol` is the negotiated ACP `protocolVersion`, `app-server` for Codex, or `claude-stream-json` for Claude Code (§22).
- **Showing it.** `legatus status` gains a `VERSION` column. `doctor` prints each provider's installed and accepted versions (§23.2), with a WARN when they differ, when none is accepted, or when the installed version is `unknown`. Showing the version on the board is a later server task.

### 23.2 Accepted version: no silent upgrades

- **One pointer, immutable snapshots.** The accepted state is a single pointer file, `versions/<provider>.json`: `{"accepted": <version>, "snapshot": <sha256>, "run_id": <id>, "accepted_at": <utc>, "note": <text>}`.
  - It points to `probes/<provider>/snapshots/<sha256>.json`, an immutable, content-addressed copy of the accepted run.
  - Only `legatus probe --accept <run-id>` (§23.3) changes the state. It writes the snapshot first, then replaces the pointer with a single rename. A reader sees either the whole old pair or the whole new pair.
  - Retention never deletes the snapshot the pointer names, or the one it named before.
- **No accepted version** (a new host or provider): sessions run, `doctor` warns "no accepted version: run legatus probe <provider>", and the first probe bootstraps it (§23.3).
- **Installed differs from accepted:** sessions still run unless §23.6 refuses. `doctor` warns, and the watch raises an `unaccepted_install` event (§23.5).
- Hosts turn off provider auto-update where the CLI allows it. The runbook records the switch per provider. Where there is none, the watch catches the change.

### 23.3 `legatus probe <provider>`

- **Isolation.** The probe starts its own child with a new Legatus state directory and a scratch workspace under `probes/tmp/<run-id>/` (mode 0700). It never loads or resumes a live session id.
  - **Shared sign-in:** it uses the provider's existing sign-in in place (`profile_dir` or `CODEX_HOME`) and never copies credential files. A copy could rotate a refresh token and log out the live sessions. The only state it may leave in the provider's own history is its own new session or thread.
  - **Cleanup:** `probes/tmp/<run-id>/` is deleted in `finally:`, and leftovers from a crash are deleted when the next probe starts.
- **Script.** The probe runs fixed steps with synthetic inputs only. Steps marked required must succeed; the rest run when the provider supports them:
  - handshake (required);
  - one short prompt and its reply (required);
  - interrupt, then a follow-up (required);
  - the model and effort list (required);
  - one model or effort switch;
  - compaction;
  - a web search;
  - a fetch;
  - one permission request per sender tier.
- **Markers.** Each synthetic input carries a fixed label:
  - `M_PROMPT`: `lyra-probe-prompt-7f3a`;
  - `M_QUERY`: `lyra probe weather paris`;
  - `M_URL`: `https://example.com/probe`.
- **Step outcomes.**
  - Each step ends `ok`, `unsupported`, `failed`, `timeout` or `skipped`. `skipped` means an earlier step it depends on did not succeed.
  - `unsupported` comes only from the provider's declared capabilities (ACP `agentCapabilities`, the Codex method list, or a static per-provider table), never from a failure. For example, agy has no fetch tool (#9880).
  - A run is `complete` only when every required step is `ok` and every other step is `ok` or `unsupported`.
- **What is stored: an allow-list shape, never data.** One builder turns packets into shapes, and it is the only path to disk. It runs before anything is written: the run file, the diff, the probe's own log lines, and partial results on failure or interrupt.
  - **Names:** method names, update kinds and object keys are stored literally only when they are in the adapter's per-provider vocabulary (`PROBE_NAMES`, shipped in code: for example `session/update`, `tool_call_update`, `rawInput`, `query`, `x.ai/tool`). Any other name becomes `?`, and the run counts the unknown names per path. `legatus probe --show-unknown` prints those names only when both stdout and stderr are a terminal. With either one redirected it refuses with exit code 4 and prints nothing. It never writes the names to a file or a log.
  - **Data-keyed maps:** maps keyed by data (environment maps, header maps, per-file maps) are listed in `PROBE_NAMES` as wildcard maps, and their keys become `*`.
  - **Lists:** list positions become `[]`. All elements merge into one entry with the sorted set of their types, for example `list<int|str>`.
  - **Values:** never stored. Only the type is kept: `str`, `int`, `float` (any JSON number with a fraction or an exponent), `bool`, `null`, `list` or `dict`. A key present with `null` is `null`; an absent key is simply absent.
  - **Markers:** a string that equals or contains a marker records only `marker: <label>` at that path.
  - **Errors:** stored as the JSON-RPC numeric code and a fixed class (`timeout`, `rpc_error`, `transport` or `refused`), never message text.
  - **Child output:** the child's stdout and stderr are never written to disk. The probe's log lines carry only step names and outcomes.
  - **Order:** paths are sorted, and type sets are sorted, so the same shapes always give byte-identical files.
- **Runs and baseline.**
  - Each run is saved as `probes/<provider>/runs/<run-id>.json`, with its version, `complete`, step outcomes and SHA-256 digest. The `run-id` is the UTC time plus 8 random hex digits.
  - Retention keeps the last 10 runs, plus any run named in an open canary record (§23.4).
  - `--accept <run-id>` takes an explicit run; there is no default, so a later run of the same version can never displace the reviewed one. It refuses a run that is not `complete`, whose version is not the installed one, or whose digest no longer matches. When a canary record is open, it also refuses any run other than the canary's. A run interrupted by Ctrl+C or a crash is saved with `complete: false`, or not at all, so it can never become a snapshot or authorize a rollout.
- **Diff and exit codes.** The probe compares a complete run with the baseline: added, removed and retyped paths, moved markers, changed unknown-name counts, and changed step outcomes. Each change is classed as:
  - `breaking`: it touches a path in the adapter's declared `READ_PATHS` for that provider, moves a marker, or turns an `ok` step into anything else;
  - `additive`: everything else, for example a new optional field the adapter does not read.
  The exit code is `0` for complete with no change, `1` for changes (with the class), `2` for no baseline (first run: every path is listed as added, and `--accept` bootstraps it), and `3` for an incomplete run.

### 23.4 Upgrading: canary, then roll

- Each host names one `canary_session` per provider in `host.json`: a real, low-risk session on that host, chosen in the runbook.
  i. The watch (§23.5) or the operator sees a new version. Install it next to the current one; nothing is removed.
  ii. Run the probe against the new binary. A `breaking` change stops here: hosts stay on the previous version until an adapter fix ships through the normal review tiers. An `additive` change may continue without a patch, with the gate reviewer's one-line note recorded in `--accept`. This matches §23.6: unknown fields are ignored. The reviewed run's id and digest go into the canary record, `canary/<provider>.json`, together with the version and start time.
  iii. Point only the canary session at the new binary (a per-session `command` override), restarted with the §16.3 drain.
  iv. The canary passes after 3 real turns completed with no `failed` turn, no `incompatible` phase (§23.6) and no adapter exception in its log, within 24 hours. A failure, or no 3 turns within 24 hours, rolls the canary back. Rolling back means pointing its `command` at the previous binary and restarting with the drain. The operator then reports in the task chat.
  v. On a pass, roll every session with the drain, then run `legatus probe --accept <canary run-id>`, which closes the canary record. A rollback also closes it, without accepting. The previous binary stays installed until the next successful roll.

### 23.5 Daily watch

- **Scheduling.** `legatus watch` runs once a day from the host scheduler: launchd, a systemd timer or Task Scheduler. It takes an exclusive lock on `watch.lock`. A second overlapping run exits 0 with a local log line.
- **Latest version.** Per provider, `latest_cmd`, an argv run without a shell and parsed like §23.1, prints the latest available version.
- **Two event kinds,** which can both be open:
  - `update_available`: latest differs from installed;
  - `unaccepted_install`: installed differs from accepted.
- **Occurrences, not one mutable record.**
  - There is at most one open condition per (host, provider, kind). Each time a condition opens or changes version (B then C then B is three changes), the watch appends a new **occurrence** to `watch-state.json`.
  - An occurrence records the sender (`watch_handle`), recipient (`watch_to`), body text and a `client_msg_id`, which is a random UUID4 generated once and persisted before any send. IDs are never derived from a counter, so a pruned history can never regenerate an old one.
  - Occurrences are never overwritten. A pending B stays pending when C appears.
  - Only `sent` occurrences of closed conditions are pruned, 30 days after closing. A pending occurrence is never pruned.
  - The same state on later runs adds nothing.
- **Exactly one visible DM.**
  i. The occurrence is written with fsync, then the file is renamed into place, before the send.
  ii. Pending occurrences are sent oldest first, each with its own stored sender, recipient, body and `client_msg_id`, and each is marked `sent` on success.
  iii. Every later run retries each pending occurrence unchanged. The server returns the existing message for a repeated `client_msg_id` from the same sender (`duplicate: true`, `messaging.py`, checked for direct messages and group chats). So a crash after the board accepted a DM, but before the host recorded it, still gives one visible DM, and a backlog of B then C delivers both, once each.
- **A failed `latest_cmd`** changes no event and sends nothing. Pending events stay eligible for the next run, and the failure is logged locally.

### 23.6 Refuse, don't guess

- An incompatible provider puts the session in phase `incompatible` with a stable `last_error` and a `doctor` FAIL. It does **not** enter the retry loop.
  - The session stays stopped until the provider's fingerprint changes, or until the operator runs `legatus restart <session>`, which authorizes exactly one fresh handshake.
  - **Fingerprint:** the resolved `command[0]`, plus every later `command` argument that names an existing file (for example `cli.js` in `node cli.js`). For each one it uses the path, size, modification time and SHA-256, together with the `version_cmd` output. Replacing only the script changes it.
  - Legatus rechecks the fingerprint every 10 minutes. An unchanged fingerprint makes no restart attempt.
  - Today an ACP protocol mismatch raises `TransportError("unsupported_protocol")`, which retries. This changes to `incompatible`.
- **ACP:** an `initialize` reply with a `protocolVersion` other than 1 gives `unsupported_protocol:<N>`, with the `doctor` text "provider speaks ACP protocol N; Legatus supports 1".
- **Codex:** the adapter requires these fields:
  - `thread.id` (str) in the `thread/start` and `thread/resume` replies;
  - `turn.id` (str) in the `turn/start` reply;
  - `data` (list) in the `model/list` reply.
  A missing or mistyped field gives `codex_field:<path>`. A missing `userAgent` only makes the version `unknown`.
- **Claude Code (§22):** the adapter requires fail-closed hook support confirmed at `initialize` (`claude_hooks`), valid settings without disallowed keys in `<profile_dir>` (`claude_settings`), absence of OS/server managed settings (`claude_managed_settings`), individual-plan `subscriptionType in {"pro", "max"}` (`claude_managed_eligible`), a `success` `initialize` reply with `models` (list) and `commands` (list), a nonempty `session_id` (str) on `system:init` / `result`, and `subtype` (str) and `is_error` (bool) on `result` (`claude_field:<path>`). (The `sdk_major:<N>` check remains available for any future packaged SDK provider.)
- **Everything else:** unknown fields are ignored, and missing optional fields fall back to generic labels (§17.9). Nothing is ever leaked.

### 23.7 Tests

- **Version source and parsing:**
  - the `agentInfo`, `userAgent` and package sources;
  - `version_cmd` with a banner, a prerelease, build metadata, empty output, a non-zero exit and a timeout;
  - `node cli.js` without `version_cmd` gives `unknown` and a `doctor` WARN.
- **`status` and `doctor`:** the `VERSION` column, and a WARN on a mismatch, on no accepted version and on `unknown`.
- **Probe redaction:** a distinctive sentinel placed in a key, a value, a method name and an error message, on a successful run and on an interrupted run, appears in no probe-owned output: run files, snapshots, the pointer, diffs, log lines, the probe command's own stdout and stderr, and leftover directories. The provider's own thread history is outside this check (§23.3). `--show-unknown` with stdout or stderr redirected exits 4, and the sentinel appears in neither capture.
- **Probe markers:** moving `M_QUERY` to another field gives a `breaking` diff.
- **Probe shapes:** canonical shapes for an int versus a float, a mixed list, missing versus null, and key order. The same input twice gives byte-identical files.
- **Probe completeness:**
  - an `unsupported` step from capabilities versus a `failed` or `timeout` required step;
  - an incomplete run exits 3;
  - `--accept` refuses an incomplete run or a version mismatch;
  - an interrupted repeat run leaves the pointer and its snapshot unchanged;
  - acceptance interrupted between the snapshot write and the pointer rename leaves readers on the whole old pair;
  - a later complete run of the same version cannot be accepted while the canary record names another run;
  - a first run exits 2 and bootstraps with `--accept`.
- **Watch:**
  - one DM per event opening or version change, B then C then B, and no DM on an unchanged state;
  - a crash between the send and the `sent` record, then a retry with the same `client_msg_id`, gives one message on a test server;
  - two overlapping runs give one DM;
  - a failing `latest_cmd` sends nothing and keeps a pending occurrence eligible;
  - board offline with B, then C, then delivery restored: B and C each appear once, in order;
  - B closes, is pruned after 30 days and reopens: one new DM with a new id.
- **Canary,** with a simulated clock: a pass after 3 clean turns; a failed turn rolls back; no 3 turns within 24 hours rolls back. Both rollbacks close the record without accepting.
- **Refusal:** ACP protocol 2, each missing Codex field, and an SDK major mismatch each end in `incompatible` with the stable `last_error`. There are zero restart attempts over a simulated hour, and a changed fingerprint clears the refusal. Replacing only the script of `node cli.js` clears it, and so does one `legatus restart`. An unchanged incompatible provider makes no automatic restart attempts.

## 24. Kimi provider (Task #186, Owner Q1=A / Q2=A + Phase 1 async compaction)

### 24.1 Native ACP transport, auth and environment isolation

- `kimi acp` (`2.9.0`) speaks native ACP v1 (`protocolVersion: 1`, `loadSession: true`), so it runs directly on `legatuslib/acp.py` with no external shim (§18 pattern).
- **Provider defaults (`config.py`):** `"kimi"`, `"kimi-code"` and `"moonshot"` all default `lyra_provider` to `"moonshot"`, default command `["kimi", "acp"]`, `profile_arg = None` and `profile_env = "KIMI_CODE_HOME"`. Operators run `kimi login --region …` out of band; Legatus never copies or mints credentials (§16).
- **Auto-update and child environment:** `provider_environment()` injects `KIMI_CODE_NO_AUTO_UPDATE=1` and `KIMI_CLI_NO_AUTO_UPDATE=1`. `RESERVED_ENV` strips `KIMI_CODE_SESSION_ID`, `KIMI_CODE_WORKSPACE_ID`, `KIMI_SESSION_ID` and `KIMI_CODE_UPDATE_REEXEC` from child environments.
- **Auto-approval guard:** `config.py` rejects `-y`, `--yolo`, `--auto` (including short-flag clusters containing `y` and `=...` forms). `health.doctor()` and session startup (`AcpSession.pre_open`) fail closed unless `<KIMI_CODE_HOME>/config.toml` keeps `default_permission_mode` unset or `"manual"`, leaves `yolo` / `default_yolo` false, and defines valid unconditional `[permission]` `ask` rules for `Write` and `Edit`. On `session/new`, `session/load`, and before each `prompt()`, `acp.py` enforces `modes.currentModeId == "default"` (and `configOptions` `mode` when present), attempting at most one reset and refusing the turn (`unsafe_provider_mode`) if it does not hold.

### 24.2 Q1=A read-only safety and ACP permissions

- Kimi `2.9.0` auto-approves `Read`, `Grep`, `Glob`, read-only `Bash`, and web tools without `session/request_permission`, so `enforces_read_permission` stays `false` and `deny_all` / guest turns never start (§18.5).
- In POSIX git repositories, Kimi's `git-cwd-write-approve` policy auto-approves `Write` and `Edit` in `default` mode unless user-configured `ask` rules match first. Live probing against `kimi 2.9.0` confirmed that its config loader (`PERMISSION_SECTION = "permission"`, `PermissionRuleSchema`, `matchPermissionRule`) ignores plural `[permissions]`, rejects bare string arrays (causing Zod to drop `[permission]`), and misses nested paths or dotfiles with `Write(*)` / `Write(**)`. Unconditional table rules in `<KIMI_CODE_HOME>/config.toml` — `[[permission.ask]] tool = "Write"` and `[[permission.ask]] tool = "Edit"` — reliably gate every write and edit through `session/request_permission`.
- Kimi's `session/request_permission` omits `kind` and `rawInput`. `acp.py` caches `(kind, rawInput, locations, title)` per `toolCallId` from incoming `tool_call` / `tool_call_update` updates and enriches `request_permission` before calling `policy.permission_choice()` (still failing closed when metadata is missing). `policy._workspace_edit()` permits `Write`'s optional `mode` (`"overwrite"` | `"append"`).
- `AskUserQuestion` permission requests (`title == "AskUserQuestion"` or `q\d+_(opt_\d+|skip)` options) always select `reject_once` / `cancelled` without recording a host-policy denial under every policy.

### 24.3 Catalog, post-turn usage, progress cards and async compaction

- Kimi exposes `configOptions` (`model` + `thinking` as `thought_level`) with no `models.availableModels`. `models.py` selects `"config_options"` mode natively and `session.py` accepts `"moonshot"` when restoring saved selections.
- Kimi can emit `usage_update` after resolving the `session/prompt` response. After `session/load`, ACP suppresses usage until the first ordinary prompt is sent, including late load frames received after the load response. Usage after the ordinary prompt response is still accepted.
- **Two-phase async compaction (`compact_mode: "async"`):** Kimi defaults to `compact = True` with `compact_mode = "async"` (agy and Grok keep `"sync"` unchanged). `AcpSession.compact()` keeps `_compacting = True` after `/compact` resolves `end_turn`, reads the Phase 1 ack chunk (`"Context compaction started"` or `"A context compaction is already running."`, failing fast with `TransportError("compact_rejected")` on `"/compact failed:"`, or closing the child and raising `compact_rejected` on any unexpected ack), then waits within the same timeout for `"Compaction completed."` (failing fast on `"Compaction cancelled."` / `"Compaction is blocked"`, or raising `agent_exited` on subprocess exit). On timeout, Legatus closes the ACP child cleanly (so Kimi's `dispose()` aborts background compaction, since `session/cancel` does not reach `cancelCompaction()`) before taking the §21 failure path. During active turns under `compact_mode == "async"`, whole `agent_message_chunk` updates matching any of the 7 Kimi compaction prefixes (6 manual markers plus `"Compacting conversation context"`) after leading whitespace are dropped without cross-chunk buffering so mid-turn auto-compaction cannot leak into replies. Kimi emits no `usage_update` on compaction completion, so `after_pct` stays `None` until the first post-turn `usage_update` of the following turn.
- `events.py` / `worksteps.py` normalize Kimi packets: `WebSearch` (`fetch` + `query` without `url` -> `search`), `FetchURL` (`other` + `url` -> `fetch`), `Glob`/`Grep` (`read` + `pattern` -> `local_search` in private progress, keeping cached search patterns intact when `completed` omits `rawInput`), and treat `current_mode_update` / `session_info_update` as known updates without disturbing `§17.8` / `§17.9.3` / `§17.10` redaction.
- `probe.py` declares `CAPABILITIES["kimi"]` / `"moonshot"` (`{"switch", "compact", "search", "fetch", "permission"}`), ensures at least one history turn exists before `compact`, records Kimi compaction prefix markers on `in/session/update.params.update.content.text` so upstream text changes trip a `breaking` diff, and resolves `kimi`'s version from `agentInfo.version` with `["kimi", "--version"]` fallback (§23).

### 24.4 Q2=A Moonshot Pool #3 zero-token quota

- `legatus kimi-quota` / `scripts/kimi_quota.py` (`legatuslib/kimi_quota.py`) runs as a profile-scoped `quota_cmd`, reading `<KIMI_CODE_HOME>` region markers/config and `<KIMI_CODE_HOME>/credentials/<key>.json` in-process and calling `GET <region_base>/usages` (`https://api.kimi.com/coding/v1/usages` or `https://api.kimi.ai/coding/v1/usages`) with redirects disabled and HTTPS enforced for non-loopback hosts.
- Task #286 renews the selected CLI OAuth grant within 30 seconds of expiry or after a usage 401. The helper uses the same regional OAuth host as credential lookup, refuses redirects and never exchanges API keys. The helper shares the CLI's `credentials/<key>.lock` from the pre-grant read through atomic replacement. A busy lock defers renewal to the next poll. A changed token pair wins. Metadata edits are preserved, with one local retry if the file changes during `fsync`.
- `quota.parse_metrics()` maps `limit_5h`, `limit_7d`, and `limit_month_total` (fallback `limit_month_code`) to `"5-hour window"`, `"Weekly window"`, and `"Monthly window"`. Tokens and raw HTTP responses are never logged, and native reporting starts with `account_report: false` (§19).

## 25. Claude idle zero-token quota poll (Task #207, Owner Choice A #12282)

Zero server, database, or web UI changes; connector-only under `connectors/legatus/`. Keeps the Anthropic pool card fresh while Claude reporter seats are idle beyond `MAX_AGE` (`600` s in `quota.py:19` / `pool_usage_stale()` in `server/lyra_server/registry.py:366-367`) via Option B: idle in-connection `control_request` (`subtype: "get_usage"`) over the attached `ClaudeConnection` (live-verified on Claude Code `2.1.336`, Max login, zero-turn mode). Zero reads of `.credentials.json` or OS Keychains; Option C (`/api/oauth/usage`) is not implemented. *(Note: `## 24.` above is already assigned to Kimi in Task #186, so this Task #207 contract is numbered `## 25.`.)*

### 25.1 Source, idle-only invariant and turn serialization

- **Wire frame:** send `{"type": "control_request", "request_id": "<req_id>", "request": {"subtype": "get_usage"}}` via `ClaudeConnection.control_request({"subtype": "get_usage"}, timeout=min(self.control_timeout, USAGE_POLL_TIMEOUT))` with `USAGE_POLL_TIMEOUT = 10` s. Never emit a `user` frame and never start a model turn.
- **Eager child lifecycle (never lazy):** a `kind: "claude"` `Session` opens its `ClaudeConnection` eagerly at Legatus startup (`Session.run()` -> `connect()` -> `open_adapter()` -> initial `beat(False)`), after `legatus restart` (`restart_provider()` -> `connect()`), and after any idle child exit (`ready_for_turn()` detects `conn is None or conn.closed`, raises `TransportError("agent_exited")`, and re-enters `connect()`), never lazily on the first user message. Because `connect()` runs `beat(False)` right after `open_adapter()` (scheduling the first idle `get_usage` poll) and `ready_for_turn()` continues periodic idle `beat(False)` check-ins every `checkin_interval_sec`, an idle Claude reporter with zero incoming messages attaches a live child and delivers a fresh `get_usage` sample to the board within one `quota_interval_seconds` interval (and keeps refreshing every `quota_interval_seconds` while idle).
- **Strictly idle-only and pre-write recheck:** `ClaudeSession.schedule_usage_refresh()` launches `get_usage` only when `self.connection is not None and not self.connection.closed`, `self.operation is None` (no active `prompt` or `compact`), `not self._control_busy` (no active `set_model` or `apply_flag_settings`), `not self._usage_unsupported`, `not self.incompatible`, `self._usage_task` is not running, and `conn.connection_identity` is non-empty and matches current on-disk `anthropic_identity(...)`. Inside the background `get_usage` task (`_refresh_usage()`), after any off-loop `anthropic_identity(...)` check and dedup lease acquisition, recheck full eligibility (`conn is self.connection`, `not conn.closed`, `self.operation is None`, `not self._control_busy`, `not self._usage_unsupported`, `not self.incompatible`, `self._usage_epoch == started_epoch`, and on-disk `anthropic_identity(...) == conn.connection_identity`) **immediately before writing** `get_usage`; if ineligible, abort and release the dedup lease without counting an error.
- **One overdue poll between queued turns (Task #467):** a busy session has no idle time, so its next turn would cancel every poll and the pool would go stale. Before `step()` claims a message, `_finish_overdue_usage_poll()` therefore waits for `get_usage` when the shared sample is at least `480` s old or missing, and polling is allowed. The account lease lets only one session on the host wait. The poll's own `10` s timeout ends the wait, and `USAGE_GAP_SECONDS` (`12` s) bounds it. A session that was just interrupted by a break-in never starts this wait, nor does a `--once` run, and a stop or restart ends it at once. A break-in that arrives during the wait is read when the poll ends, so at most about `10` s later. A session inside one very long turn still cannot poll.
- **Non-blocking check-in:** `ClaudeSession.usage_for_checkin()` mirrors `CodexSession.usage_for_checkin()` (`codex.py:339-343`) — refreshes on-disk identity off-loop (`asyncio.to_thread`), schedules the background `asyncio.Task` if idle and due, and immediately returns the current valid merged `Sample` (or `None`) without stalling check-ins or heartbeats. Provide `async def poll_usage_once(self, *, timeout=USAGE_POLL_TIMEOUT)` for `probe.py` and deterministic tests.
- **Shared serialization gate, cancellation and generation barrier:** `_begin(operation)` (entering `prompt` or `compact`), `set_model()`, `apply_flag_settings()`, `close()`, and `_on_conn_close()` all share the same `_cancel_usage_poll()` serialization gate. Before writing either `set_model` or `apply_flag_settings` (and before `_begin()`), set `self._control_busy = True` (cleared in `finally:` for `set_model` / `apply_flag_settings`, rejecting concurrent control calls when `self.operation` or `self._control_busy` is active), cancel any in-flight `self._usage_task` synchronously (popping `req_id` from `conn._pending` so late replies are ignored without delaying turns or switches), increment monotonic `self._usage_epoch`, and release the per-account `in_flight_owner` dedup lease without counting an error or advancing backoff. When a `get_usage` reply arrives, discard it if `conn is not self.connection`, `conn.closed`, `self.operation is not None`, `self._control_busy`, `self._usage_epoch != started_epoch`, or on-disk `anthropic_identity(...) != conn.connection_identity`. During an active turn, rely solely on in-band `rate_limit_event` frames.
- **Unsupported classification without raw error leaks:** extend `ClaudeControlError` (`claude.py:107-112`) with `unsupported=False`, set inside `ClaudeConnection._handle_control_response()` (`claude.py:1051-1054`) by matching `resp.get("error")` against a closed regex `UNSUPPORTED_CONTROL_RE` (covering unknown/unsupported/unrecognized/not implemented subtype/control/request/method messages) without storing or logging the raw error string. On `ClaudeControlError(unsupported=True)`, latch `self._usage_unsupported = True` for that `ClaudeConnection` (cleared on fresh `open()`), record clean `"unsupported"` status, never raise `Incompatible`, never close the child, and leave in-band `rate_limit_event` active.

### 25.2 Allow-list parsing, normalization, privacy and fail-closed rules

Pure helper `parse_claude_usage(payload, *, wall_now=None)` in `claude.py` (using shared `quota.parse_iso_epoch_seconds(raw)`):

- **Top-level allow-list:** `payload` must be a `dict`; read **only** `rate_limits_available` and `rate_limits`. Drop `session`, `behaviors`, `extra_usage`, `subscription_type`, and all unknown keys immediately without retaining, forwarding, or logging them. Never log raw `get_usage` responses or raw `control_response` error strings.
- **Availability gate:** require `payload.get("rate_limits_available") is True` (strict boolean `True`; `False`, `None`, missing, `1`, or `"true"` -> return `None`).
- **`rate_limits` allow-list (v1 two main windows):** must be a `dict`; read **only** `five_hour` (`"5-hour window"`) and `seven_day` (`"Weekly window"`). Explicitly ignore and drop `model_scoped`, `seven_day_opus`, `seven_day_sonnet`, `extra_usage`, and all sibling keys without logging (v1 matches the two main windows rendered on the board card; model-scoped windows can be added later with a proper `group`).
- **Fail-closed structure checks:** if `five_hour` or `seven_day` is present and not `None`, it must be a `dict`. Any structural or type violation rejects the **entire** payload (`return None`).
- **Utilization extraction and `0..100` scale:** for each window (`five_hour` and `seven_day`):
  - Check explicit presence `if "utilization_precise" in w and w["utilization_precise"] is not None:` (never Python `or`, so `0` / `0.0` is preserved). Validate `type(val) in (int, float)` (rejecting `bool`), `math.isfinite(val)`, and `0.0 <= float(val) <= 100.0`. If `utilization_precise` is present and non-`None` but invalid, **fail closed** and reject the entire payload (never fall back to `utilization`).
  - Otherwise read `"utilization"`: must be present, `type(val) in (int, float)` (not `bool`), `math.isfinite(val)`, and `0.0 <= float(val) <= 100.0`; else reject the entire payload.
  - `get_usage` utilization values are always on the `0..100` percentage scale (never multiply values `<= 1.0` by `100`, e.g., `0.5` is `0.5%` used). Compute `used_pct = round(float(val), 1)` and `remaining_pct = round(100.0 - used_pct, 1)`.
- **`resets_at` ISO-8601 to epoch seconds (`quota.parse_iso_epoch_seconds`):**
  - Absent or `None`: omit `"resets_at"` from the metric row (valid for 0%-used windows).
  - Present and non-`None`: must be a non-empty offset-aware ISO-8601 `str` (trailing `Z`/`z` mapped to `+00:00`, `>6` fractional digits truncated to `6` for Python 3.9/3.10 `datetime.fromisoformat`; naive timestamps, bare digit strings, non-strings, invalid dates, and epoch `<= 0` fail closed and reject the entire payload).
  - Convert to integer epoch seconds as a decimal string `str(int(ts))` (matching `claude.py:1800`, `codex.py:31`, `quota._parse_reset_timestamp()`, `registry.clean_usage()`, and `app.js` `resetAt()`), and drop any window whose `ts <= wall_now`.
- **Canonical naming and empty rejection:** map `five_hour` -> `"5-hour window"` and `seven_day` -> `"Weekly window"` (in that fixed order). If neither window yields a valid unexpired metric, return `None`.

### 25.3 Window merging, reset-boundary expiry and in-band precedence

Fixes the pre-existing gaps in `claude.py:1801-1803, 1942-1952` and `pool.py:274-280`:

- Replace single-row overwrite `self.sample = Sample([row], ...)` with per-window storage keyed by canonical metric name (`dict[str, WindowEntry]` storing `row`, `measured` monotonic, `timestamp` wall, `reset_ts: int | None`, and `source: "in_band" | "poll"`), pinned to `conn.connection_identity`.
- **In-band `rate_limit_event` (`_on_frame`):**
  - Narrow `RATE_LIMIT_LABELS` (`claude.py:92-104`) so **only** `"seven_day"`, `"weekly"`, and `"7d"` map to `"Weekly window"` (`"five_hour"` / `"5h"` / `"session"` -> `"5-hour window"`; `"overage"` -> `"Overage"`). Explicitly **drop** model- and app-scoped in-band `rateLimitType` values (`seven_day_opus`, `seven_day_sonnet`, `seven_day_oauth_apps`, `seven_day_cowork`, and any other `seven_day_*` subtype) in `_on_frame()` before touching window state, so a model- or app-scoped in-band event can never overwrite the account's overall `"Weekly window"` or emit a bogus `"Claude window"` fallback row (truly unrecognized non-scoped types keep the sanitized `"Claude window"` fallback).
  - Preserve the existing `0..1` fraction -> `0..100` pct scaling (`0.0 <= float(util) <= 1.0`), parse numeric `resetsAt` to epoch seconds `reset_ts`, drop the window if `reset_ts is not None and reset_ts <= wall_now`, **merge** surviving windows by canonical name instead of erasing siblings, and publish the merged window to the shared per-account coordinator for `conn.connection_identity`. *(Pre-existing nit, noted without altering the in-band heuristic: `0.0 <= float(util) <= 1.0` cannot distinguish an integer `utilization == 1` meaning `1%` vs `100%`; idle `get_usage` is authoritative on the explicit `0..100` scale.)*
- **Partial `get_usage` results (Task #458).** Each returned main window replaces its previous measurement. An omitted or null main window keeps its original clocks until its reset or the 600 s age limit. An explicitly expired row clears its old value. A live in-band event measured after the poll started takes precedence. Older auxiliary rows expire on success.
- **Read-time expiry and identity check (`rate_limits_usage()`):** verifies `conn` is open and on-disk `anthropic_identity(...) == conn.connection_identity` (non-empty); on mismatch clears local window state and returns `None`. Prunes every individual window where `mono_now - entry.measured >= MAX_AGE` (`600` s) or `entry.reset_ts is not None and entry.reset_ts <= wall_now`. Orders surviving metrics deterministically (`"5-hour window"`, `"Weekly window"`, `"Overage"`, `"Claude window"`), returns `None` if empty, and sets `Sample.measured = max(e.measured)` with `Sample.timestamp` from the corresponding entry so surviving windows are `< 600` s old and unexpired while `native_usage_receipt` advances cleanly on fresh measurements and never extends grace on retries.
- **Defense in depth (`pool.py`):** `PoolReporting.exchange()` also drops any `native_in_band` sample failing `quota._sample_period_ended(sample, self.cache.wall())`.

### 25.4 Polling cadence, per-account deduplication and error backoff

- **Config (`config.py`):** for `kind: "claude"` (both `profile_dir` and `profile: "host"`), `quota_interval_seconds` defaults to `300` with a hard minimum of `300` seconds. Explicit `providers.<claude>.quota_interval_seconds` that is non-`int` (including `bool`) or `< 300` is refused at config load; when omitted on the Claude provider, inherit `max(300, host_quota_interval_seconds)` if top-level `quota_interval_seconds` is set (keeping multi-provider hosts with `180` s for agy valid), else `300`. Explicit `quota_cmd` on `kind: "claude"` is refused at config load. `Session.reload()` propagates updated `quota_interval_seconds` to `ClaudeSession`.
- **Host-shared coordinator (`ClaudeUsageCoordinator` on `QuotaCache`):** `host.py` already constructs one `QuotaCache()` shared across all `Session` instances on the host; `Session.__init__` passes `quota_cache=self.pool.cache` and `quota_interval_seconds=cfg["quota_interval_seconds"]` to `ClaudeSession` (standalone `ClaudeSession` uses a private coordinator and default `300` s). Keyed by verified `("anthropic", account_id)` where `account_id = conn.connection_identity`; unidentified profiles never poll or share samples.
- **Single-flight deduplication:** at most one `get_usage` request may be in flight per `account_id` across all sessions on the host (`in_flight_owner` lease tied to the live `ClaudeConnection`), and at most one poll runs per `interval` (`>= 300` s) across all sessions sharing that `account_id` (including mixed `profile: "host"` and `profile_dir` seats on the same Anthropic account). Distinct accounts maintain independent schedules and isolated caches.
- **In-band suppression (Task #458).** At each eligible idle check-in, skip polling while both main windows are live and younger than the configured interval. Missing, reset or stale siblings release this suppression immediately. Actual RPC reservations and error backoff still enforce `next_poll_at` across sessions.
- **Profile-switch barrier:** track per-profile generation keyed by canonical profile key (`("claude", "host")` for host mode, `("claude", str(Path(profile_dir).resolve()))` for isolated mode); an `A -> B` switch drops local windows and requires a fresh post-switch measurement before exposing any pre-existing coordinator sample for `B` (§19.3).
- **Error backoff:** on transient failure (`ClaudeControlError(unsupported=False)`, timeout, transport/OS error, `rate_limits_available: false`, malformed payload, or zero surviving unexpired windows), increment `consecutive_errors` and wait `60` -> `180` -> `300` -> `600` -> `1200` -> `2400` -> `max(interval, 3600)` s before the next poll (Task #467). The first retry comes well before a `600` s sample expires. The delay replaces the interval reserved when the request was written. Log only a fixed diagnostic token (`control_error`, `timeout`, `rate_limits_unavailable`, `invalid_usage_payload`, `unavailable`, `identity_changed`, `cancelled`; `legatus run` prefixes each line with its time), and never refresh or extend an existing sample's timestamps. Reset `consecutive_errors = 0` only on a successful `get_usage` poll.
- **Cancellation release:** cancelling or aborting an in-flight or queued `get_usage` poll on turn or compaction start (`_begin()`), `set_model` / `apply_flag_settings`, pre-write eligibility recheck failure, or connection close releases `in_flight_owner` synchronously without incrementing `consecutive_errors`. It also restores the `next_poll_at` from before the write. A request that was already written keeps a floor of `30` s after the write, so quick turn starts across several sessions cannot send one request each (Task #467).

### 25.5 Host-setup mode (`profile: "host"`) and `native_in_band` parity

- Host-setup mode (§22.13) uses the **identical `native_in_band` path** as isolated `profile_dir` mode across `config.py`, `claude.py`, `quota.py`, `session.py`, `pool.py`, and `health.py`:
  - `ClaudeSession.native_quota = True` and `pool.py`'s `native_in_band = self.cfg.get("kind") in ("codex", "claude")` apply identically.
  - Identity resolves host `~/.claude.json` via `anthropic_identity("")` (ignoring any inherited `CLAUDE_CONFIG_DIR`), frozen onto `conn.connection_identity` at `open()` and re-verified before/after `get_usage` and on every check-in.
  - Profile-switch barrier uses canonical key `("claude", "host")` (never `None`), so an on-disk `~/.claude.json` switch `A -> B` drops stale windows and omits `usage` identically to `profile_dir` mode.
  - `restored_reporter`, `expected_usage_pool_id`, `MAX_AGE` (`600` s), `_sample_period_ended()`, `quota_interval_seconds` (default/min `300`), and `pool_reporting.quota` (`"ready"` / `"waiting"` / `"unsupported"`) behave identically in host mode and isolated mode.

### 25.6 Versions, §23 probe and daily watch

- **Clean unsupported runtime state:** when `get_usage` returns `ClaudeControlError(unsupported=True)`, latch `self._usage_unsupported = True` on that `ClaudeConnection`, surface `pool_reporting.quota = "unsupported"` when no unexpired in-band sample exists (`legatus status` and `legatus doctor` show `INFO ... quota unsupported`, never `FAIL`), never enter `Incompatible` (§23.6), never restart the child, and keep in-band `rate_limit_event` active.
- **§23.3 Probe (`probe.py`) — outcome and metric names only, zero body capture:**
  - Add `"usage"` to `STEPS` (optional; `REQUIRED` stays `handshake`, `reply`, `interrupt_followup`, `models`) and add `"usage"` to `CAPABILITIES["claude"]` (`unsupported` on non-Claude providers). Add only `get_usage` to `CLAUDE_NAMES` (`PROBE_NAMES["claude"]`) so outgoing `out/control_request/get_usage` is named cleanly (do **not** add `get_usage` response-body keys to `CLAUDE_NAMES`).
  - Run `"usage"` for `kind: "claude"` immediately after `"handshake"` while idle (before `"reply"`), calling `adapter.poll_usage_once(timeout=min(timeout, 10))`. The `"usage"` step records **only** its step outcome (`ok`, `unsupported`, `failed`, or `timeout`) and, when `ok`, the canonical parsed metric names (`usage_metrics`, strictly a subset of `["5-hour window", "Weekly window"]`).
  - **Never walk `get_usage` response bodies (`Shape._packet_claude`):** on `direction == "in"` `control_response` correlated to `get_usage`, never pass the response body to `Shape.walk()` (return early without walking `in/control_response/get_usage` and without adding `control_error` on `unsupported`), so zero keys from any `get_usage` response body (`session`, `behaviors`, `extra_usage`, `model_scoped[]`, or `rate_limits`) ever reach `shape.paths`, `shape.unknown`, run files, snapshots, diffs, or `--show-unknown`, and harmless response shape changes cannot produce false `breaking` diffs.
  - **Fail closed on uncorrelated `control_response`:** if an incoming `control_response` cannot be correlated to an outgoing `control_request` sent by the probe (`(opposite, req_id)` missing from `self.requests`), drop its `response` payload (and `error` text) before any shape capture (`Shape.walk()`), preventing a mismatched `request_id` from smuggling a `get_usage` or other private payload into probe outputs or `--show-unknown`.
  - **Outcome and exit-code precedence (single rule):** valid parsed sample (at least one unexpired main window) -> `steps["usage"] = "ok"` (`complete` unaffected); explicit unsupported CLI control error (`ClaudeControlError(unsupported=True)`) -> `steps["usage"] = "unsupported"` (`complete` remains `True` on its own, and `step/usage` `ok -> unsupported` against an accepted baseline is the **only** `breaking` case for `usage`, exiting **`1`** and halting the §23.4 canary); malformed or invalid payload, `rate_limits_available: false`, zero unexpired windows, transient `ClaudeControlError(unsupported=False)`, transport error, or timeout -> `steps["usage"] = "failed"` (or `"timeout"`), forcing `complete = False` and exit **`3`** (never acceptable via `--accept`).
- **§23.5 Daily watch (no new watch condition in v1):** keep Claude hosts on pinned binaries (`DISABLE_UPDATES=1`, `DISABLE_AUTOUPDATER=1`), existing daily `legatus watch` (`update_available` / `unaccepted_install`), and `legatus status` / `legatus doctor` (`INFO ... quota unsupported`). Drop any new watch condition from v1; if added in a future revision, it must key on a persisted capability state (`usage_capability: supported|unsupported` per connection fingerprint), never on sample readiness (`pool_reporting.quota`).

### 25.7 Tests and verification gates

- **`fake_claude_cli.py`:** add `get_usage` handler supporting default 2.1.336-shaped payload (including `model_scoped[]`, `session`, `behaviors`, and `extra_usage` carrying privacy sentinels when configured), scripted response sequences, `unsupported` (`unknown control subtype: get_usage`), generic `error`, `rate_limits_available: false`, timeout/hang, malformed payloads (non-dict, `bool` utilization, out-of-range/`NaN`/`inf`, naive/invalid `resets_at`), expired `resets_at`, `unsupported_usage`, a mismatched-`request_id` uncorrelated `control_response` carrying sentinel keys/values, delayed `get_usage` / delayed `set_model` / delayed `apply_flag_settings` hooks for serialization ordering tests, and tracing/asserting `get_usage` is never received during an active turn.
- **Parser and fail-closed matrix:** `utilization_precise` preferred over `utilization` (including `0.0` vs non-zero `utilization`, and `0.5` remaining `0.5%`, never `50%`); fallback when `utilization_precise` absent/`None`; corrupt `utilization_precise` fails closed without fallback; ISO-8601 `resets_at` (`Z`, `+00:00`, `>6` fractional digits) -> decimal epoch seconds string; `resets_at: null` omitted; naive/invalid/non-string `resets_at` fails closed; ended `resets_at <= now` dropped (all-ended fails closed); `model_scoped[]` (including sentinels), `session`, `behaviors`, and `extra_usage` ignored/dropped cleanly without logging in both `parse_claude_usage()` and `legatus probe claude` (and absent from metrics, logs, `status.json`, `doctor`, check-in payloads, and probe runs/snapshots/stdout/stderr/`--show-unknown`), emitting only `"5-hour window"` and `"Weekly window"`.
- **Window merge, non-collision and expiry (`claude.py`, `pool.py`):** separate `five_hour` and `seven_day` `rate_limit_event` frames merge cleanly without overwriting each other; explicit **in-band weekly-window non-collision test** confirming that after `"Weekly window"` (`seven_day`) is recorded (via `get_usage` or `rate_limit_event`), subsequent in-band `seven_day_sonnet`, `seven_day_opus`, `seven_day_oauth_apps`, and `seven_day_cowork` events are dropped cleanly without overwriting `"Weekly window"` or emitting `"Claude window"` (updating the `test_legatus_claude.py:1143-1169` subtest loop accordingly); per-window `MAX_AGE` (`600` s) and `resets_at <= wall_now` pruning; `pool.py` rejects ended `native_in_band` samples via `_sample_period_ended()`.
- **Idle cold-start/restart, turn/control serialization, deduplication and backoff:** explicit **idle cold-start and restart test** (start and restart a `kind: "claude"` `Session` — both isolated `profile_dir` and host `profile: "host"` — with zero incoming messages, assert the child opens eagerly without waiting for any prompt, and verify a fresh `get_usage` sample is delivered to the board within one `quota_interval_seconds` interval with zero model turns); `get_usage` runs only while idle and never during active `prompt`/`compact`/`set_model`/`apply_flag_settings`; entering `prompt` or `compact` cancels in-flight `get_usage` without delaying turn start and discards stale replies; test **both orderings** for `set_model` and `apply_flag_settings` (*poll, then switch*: in-flight `get_usage` is cancelled before `set_model` / `apply_flag_settings` is written, `_usage_epoch` bumps, dedup lease is released without incrementing `consecutive_errors` or backoff, switch succeeds, and late `get_usage` replies are discarded; *switch, then poll*: while `set_model` / `apply_flag_settings` holds `_control_busy = True`, `usage_for_checkin()` / `schedule_usage_refresh()` and the pre-write eligibility recheck write zero `get_usage` frames, and idle polling resumes cleanly once the switch finishes); two sibling sessions sharing an Anthropic account (isolated+isolated, host+host, and host+isolated) trigger only one `get_usage` poll per `>= 300` s interval and share the verified sample; two distinct accounts poll independently; on-disk identity switch `A -> B` mid-flight or across check-ins drops old windows and never attaches `A` to `B`; transient errors follow the §25.4 backoff without extending prior sample grace and reset to `0` on next success; `unsupported` latches cleanly per connection with zero retries, zero `Incompatible` refusal, `quota unsupported` in `status`/`doctor`, and continued in-band `rate_limit_event`.
- **Config and host-mode parity:** `quota_interval_seconds` default `300`, explicit `< 300` refused on `kind: "claude"`, host-level `180` floored to `300` for Claude while non-Claude retains `180`, `quota_cmd` refused on `kind: "claude"`, `Session.reload()` propagates interval; host-mode (`profile: "host"`) check-in, idle `get_usage`, identity-switch drop, and board pool acceptance.
- **§23 Probe tests (and no v1 watch condition):** `legatus probe claude` passes `"usage"` in both isolated and host modes, records only step outcome plus canonical `usage_metrics` (`["5-hour window", "Weekly window"]`), never passes `get_usage` response bodies to `Shape.walk()` (verify zero keys/sentinels from `session`, `behaviors`, `extra_usage`, `model_scoped[]`, or `rate_limits` appear in run files, snapshots, diffs, or `--show-unknown`, and harmless extra fields in a valid `get_usage` response do not cause a `breaking` diff); **mismatched response-ID negative test** (fake CLI emits an uncorrelated `control_response` with unknown/mismatched `request_id` carrying sentinel keys/values -> assert payload is dropped before shape capture and zero sentinels appear in run files, snapshots, diffs, or `--show-unknown`); precedence tests (`malformed` / `invalid` / `unavailable` / transient error / timeout -> `steps["usage"] = "failed"` or `"timeout"`, `complete = False`, exit `3`, refused by `--accept`; baseline `ok` -> candidate `unsupported` -> `breaking` diff, exit `1`; standalone `unsupported` -> `complete = True`, `steps["usage"] == "unsupported"`); confirm `watch.py` keeps existing §23.5 behavior unchanged (no v1 `usage_unsupported` watch condition).
- **Cross-platform and privacy gates:** POSIX and Windows (`_platform="win32"`, `USERPROFILE`, `PureWindowsPath`, launcher/job checks) fixtures, full suite run under `umask 022` verifying private `0600`/`0700` modes on all written state and probe files, stdlib-only Python 3.9+, broken-`HOME` non-host regression, and `scripts/public_audit.py --git-ref HEAD --check-history` clean (`0` findings).

## 26. Silent Break-in UX & Live Working Detail Preservation (Task #228)

- **Silent `steer` settlement (`events.py`, `session.py`):** When an active or preparing turn is cancelled with `cancel_reason == "steer"` (across **both** same-conversation and cross-conversation break-ins), Legatus suppresses all synthetic pause chat replies (`CANCEL_REPLIES["steer"] = ""`, `is_silent_cancel("steer") == True`) and settles the interrupted turn via dedicated ledger state `"steer_paused_pending"` and `Session.finish_steer_pause(mid, record)` — posting **zero** `client.reply()` and **zero** `client.react("👍")`, marking the interrupted turn (and any coalesced batch members) `acked` (`outcome="steer_paused"`), and closing its progress card with `close_progress(mid)` (`phase="done"`, which clears `owner_work_detail` strictly for `mid`). Both `interrupt()` and `recover()` (single and batch entries, including pre-upgrade `reply_pending` / retried `reply_unconfirmed` records with `cancel_reason == "steer"` coerced by `_coerce_silent_cancel()`) route `"steer"` through `steer_paused_pending` / `finish_steer_pause`, preventing crash-recovery or upgrade resurrection of synthetic `"Paused for ..."` messages.
- **Live `Break in` working detail & no idle flicker (`events.py`, `worksteps.py`, `session.py`, `messaging.py`):**
  - On steer interrupt (`interrupt("steer")`), `Session._emit_steer_break_in_progress()` emits an immediate `"Break in"` working-detail update while cancelling the interrupted child (`Working` only without bullets when `summary.guest` or `audience == "coarse"` so cross-chat/guest privacy stays intact; `owner_progress` preserves `Break in — Owner/Senator (#<id>)` for the Work Inspector). If another `report_working()` PUT is already in flight on `mid`, `_emit_steer_break_in_progress()` queues `(note, bullets, owner_progress)` into `_pending_steer_progress[mid]`, the in-flight writer drains it sequentially before signaling completion, and `finish_steer_pause()`, closed-lease settlement, and `recover()` (for `acked + progress_done_pending` records whose `outcome == "steer_paused"` or silent `cancel_reason`) wait/call `close_progress(mid, defer_if_in_flight=True)` (which transfers `mid` from `close_after_working` into `_closing_progress_mids` under `progress_lock` and defers `"done"` to the in-flight writer thread strictly after the queued `"Break in"` PUT if still running, while retaining `progress_done_pending=True` in the ledger for crash recovery). Keeping `mid` in `_closing_progress_mids` until both `client.progress(mid, "done")` and `_clear_progress_done_pending(mid)` complete ensures concurrent same-process `recover()` does not issue duplicate `"done"` PUTs (preserving `progress_done_pending=True` on transient errors for subsequent recovery). Server `set_progress()` (`messaging.py`) exempts the first non-coarse `'working' ('Break in')` transition from the 2-second event-stream throttle and guards `owner_work_detail` updates by active-message ownership (`_can_update_owner_progress`), while `work_inspector.py` prefers verified active `active_message_id` over stale older progress timestamps so late old-turn `"Break in"` updates never displace newer turn details.
  - Between the interrupted turn ending, `step()` polling, and `prepare_claim_model()` refreshing models on the claim, `turn_batch` / `handle_claim_batch` record `_mark_steer_handoff()` and skip the trailing idle `beat(False)`, `ready_for_turn()` passes `presence_busy=True` to `_beat_idle()` -> `checkin_model()` (keeping `status.busy=True` on the wire and omitting `"active_message_id": None` while `self._steer_keep_busy` is True, without altering `busy=False` for `models.after_checkin`), and if the next `step()` finds no claimable message, `_flush_steer_idle()` resets presence back to `beat(False)`.
  - On starting the true break-in turn (`steer_interrupted is True` or matching `_last_steer_handoff` when `steer_interrupted is not False` — never on `fallback_queued`), `_provider_turn()` refreshes `next_beat = 0` and invokes `Summary.mark_break_in()` (`self._break_in_label` preserved across `Summary._reset()` on `turn.started`, cleared on `restrict_progress()`), prepending the `Break in` step in `WorkSteps.packet()` (`active` until real plan/tool steps start, then `done`).
- **Out-of-order reply guard (`server/lyra_server/static/lifecycle.js`, `messaging.py`, `registry.py`):** In `LyraLifecycle.replied(msg, msgs)`, an explicit reply `m` targeting an earlier message (`typeof m.reply_to.id === 'number' && m.reply_to.id < msg.id`) no longer triggers the unthreaded heuristic (`m.id > msg.id`), keeping a newer break-in turn's live working detail bubble visible while an interrupted older turn settles. Server-side `_close_conversation_progress(..., up_to_id=reply_to_id)` caps at `id <= up_to_id`, while `_active_message_work`, `_maybe_start_thinking_in_tx()`, and `message_lifecycle()` apply `reply_to_id IS NULL OR reply_to_id >= m.id` so an explicit out-of-order reply to an older message never wipes newer `message_progress`, `owner_work_detail`, running `agent_steer` state, or initial `thinking` progress.

## 27. API usage and release reporting (Task #264 Batch C)

Batch B gave the server a usage ledger, API pools and Legatus drift. This section covers what Legatus reports to it. No server change ships with it.

- **Check-in.**
  - **Release.** `host.run` reads the running managed release once, via `release.running_release()`: the tag, the pin's `legatus_tree` and `RELEASE_PROTOCOL`. Each session sends it as `connector_release`. A source checkout, or a pin that cannot be read, sends nothing, and the board shows an unknown build instead of drift.
  - **Billing mode.** `billing_mode` (`subscription`, `api` or `local`) can be set on a provider or session, and defaults to `api` when `auth_mode` is `api_key`. A seat with `billing_mode: api` drops subscription `account` and `usage`, like an `api_key` seat.
  - **API key hash.** Such a seat sends `api_account: {provider, key}`, where `key` is the first 32 hex characters of HMAC-SHA256(`account_secret`, `lyra-api-account-v1\n<provider>\n<api key>`). The key comes from the provider environment: Claude `ANTHROPIC_API_KEY`, Codex `OPENAI_API_KEY` / `CODEX_API_KEY`, or the variable named by `api_key_env`. The key itself is never sent or stored.
    - All four provider kinds accept `api_key_env`. A session can override its provider's variable name or clear it with `null`. For example, a Google ACP seat billed by API can name `GEMINI_API_KEY`.
  - **API pools are gated.** `api_account` is sent after the server advertises `features.api_pools == 1`. The seat remembers this capability for the same server across restarts and revokes it on a response without the flag. An unchanged API check-in that omits the account retains pool membership. An explicit removal, provider change or change out of API mode detaches the old account. A server that reports API pools to `/api/v1/me` as `cloud` would otherwise refuse the pooled seat on its next start (`api_key_requires_unpooled_handle`).
  - **The start gate.** The gate accepts `pool_kind` `local` or `api`, for `api_key` and `billing_mode: api` seats alike.
  - **Capability.** Claude and Codex seats announce `capabilities.usage_ledger: true`. An attached ACP seat advertises it only after an Antigravity or DeepSeek Harness handshake and a measured call in that session. Other ACP seats can report `billing_mode: api` without telemetry.
- **Usage rows.** An adapter emits one `{"kind": "billing", "rows": [...]}` event per provider turn, before `turn.finished` or `error`, including for cancelled and failed turns that consumed tokens.
  - Rows are per model and price tier, with mutually exclusive `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens` and `thinking_tokens`. A bucket that was not measured is `null`.
  - **Claude:** each API call's usage, keyed by `message.id` (subagent calls included; later frames only raise the counts). Output includes thinking, which the API does not report apart, so `thinking_tokens` is `null`.
    - Match stream starts and deltas on the parent tool lane. A matching per-turn result or the growth of a model counter may complete a missing or short output count. Never add the same call twice. An explicit zero stays distinct from an absent measurement. The first aggregate alone on resume supplies a baseline.
    - Measured `/compact` operations use `compact:<sha256(request_id)>` as the turn ID, independent of prompt counters. A missing measurement produces a diagnostic without an estimated charge.
    - Requests over a model's long-context threshold (Haiku 5.5: 100K prompt tokens) form their own row.
    - The runtime's `modelUsage[model].costUSD` is attached only for the Anthropic provider when `modelUsage` reconciles exactly with those calls, either as this turn's figures or as the growth of the process total since the last result.
  - **Codex:** the turn's growth of the thread's cumulative `tokenUsage.total` (inclusive counts, per the app-server schema), with cached input taken out of input and reasoning out of output; `cacheWriteInputTokens`, when present, stays inside input (OpenAI bills no cache-write premium).
    - The baseline resets on a new, resumed or rotated thread, and a counter that goes down is a new baseline. The first total after a resume is a baseline, not billed.
    - Compaction updates are not counted on their own and land on the next prompt turn. Growth no row has billed yet
      is kept across prompts and reconnects (only the baseline resets), and a cancelled task bills what it counted.
    - Rate-limit metrics carry `window_sec` (300 and 10,080 minutes).
  - **Antigravity ACP (Task #274).** The agy 1.5.27 handshake identifies `Antigravity ACP Server`, including behind a wrapper. For a UUID session ID, `agy_usage.py` reads only the selected profile's `antigravity-cli/brain/<sessionId>/.system_generated/logs/transcript.jsonl`. The board gets token counts and model IDs only.
    - Sample the last step before each ordinary prompt. On return, cancellation or error, read backwards to the new `USER_INPUT`. Count each new terminal `MODEL` / `PLANNER_RESPONSE` step once, grouped by its own model, including worker steps. Indexes survive file rewrites. A missing resume baseline, unreadable transcript or ambiguous boundary produces no rows. Incomplete tails get two brief retries off the event loop.
    - A valid turn with no measured calls preserves the existing capability. A redirected transcript clears it and produces no rows.
    - `input_tokens` excludes `cache_read_tokens`. `output_tokens` includes reasoning. Separate thinking and cache writes are unmeasured and remain null. Checkpoints have no call model. Neither checkpoints nor ACP occupancy (`used`, `size`, `totalTokens`) supply billing counts.
  - **DeepSeek Harness ACP (Task #282).** The `deepseek-harness-acp` handshake enables `session/resume` when advertised. Before each dispatch, record the file identity and append offset of that workspace and session's `session.v4.jsonl.zstd`. Decode only new frames using a local `zstd` executable from a standard system or Homebrew location. Limit the append to 32 MiB compressed and 64 MiB decoded.
    - Require a complete single turn. Count measured attempts, including retries, from their usage or terminal stream sample. Separate cache tokens from input and subtract reasoning from output. Use the response model, or the selected ACP route for interrupted attempts. Never send content or context occupancy.
    - The last frame can arrive after the ACP reply. Retry from the original dispatch offset on same-file growth or incomplete reads, with up to four waits totaling 800 ms. Stop on replacement, shrinkage or overflow. Only a stable, complete append can emit rows. If two dispatches share an unchanged offset after a timeout, the next record cannot be attributed safely. Resume metering once the baseline advances.
    - Missing resume baselines, redirected paths, torn frames or ambiguous usage yield no rows. The missing-usage counter in `legatus doctor` and the log cover both dsh and Claude.
    - While attached and connected, a new dsh meter sends only `usage_pending: true` until its first measurement. A measured turn switches to `usage_ledger: true`. A failed measurement clears both flags and stays failed across ACP reconnects in this Legatus process until a measured turn. Reopening after success starts pending again. A complete turn with no calls preserves the state and adds no missing-usage diagnostic.
- **Outbox** (`usage_outbox.py`, `sessions/<handle>/usage-outbox.jsonl`).
  - **Writing.** The session stamps the rows with turn id `<CLI turn id>:<n>` (a repair or recovery prompt in the same claim is its own turn), line numbers, the finish time and the anchor message. It appends them with fsync before anything is posted.
  - **Limits.** At most 20,000 rows, kept separate from the 500-entry `ledger.json`. Beyond the cap a turn is dropped and counted.
  - **Draining.**
    - It drains after a check-in whose reply says `features.usage_ledger == 1`, at most 100 rows per `POST /api/v1/usage/turns` and never splitting a turn, so an older server never sees the route.
    - `created` and `duplicate` rows leave the outbox. `conflict` and `invalid` rows move to `usage-rejects.jsonl`, and `legatus doctor` warns about them.
    - A 503, a network error or an unexpected reply keeps every row and backs off from 30 s, doubling up to 15 min.
  - **After a restart** the next process resends from the outbox, and the server answers `duplicate` for rows it already has.

## 28. Manifest-gated idle auto-upgrade (Task #301 Batch 2)

Batch 1 exposed `features.legatus_release == 1` and `legatus_release` on `/api/v1/presence/checkin`. Batch 2 adds opt-in host-level idle auto-upgrade inside `legatuslib/auto_upgrade.py` and its supporting modules, disabled by default (`auto_upgrade.enabled: false`).

- **Configuration (`host.json` `auto_upgrade`):**
  - `enabled` (`false` default), `source` (local clone path validated through `config.local_path()`, required when enabled, refused inside cloud/sync directories), `fetch` (`true`), `remote` (`"origin"`), `fetch_timeout_seconds` (`60`, `10..300`), `quiet_seconds` (`120`, `30..3600`), `check_interval_seconds` (`300`, `60..86400`), `jitter_seconds` (`60`, `0..600` deterministic SHA-256 stagger per `hostname:root` + target tag), `max_backoff_seconds` (`3600`, `300..86400`, `>= check_interval_seconds`), `probation_seconds` (`180`, `30..3600`), `restart_mode` (`"service"` or `"stage_only"`), and optional `service_name` override for multi-service hosts.
- **Linux system units (Task #319)**
  - Set `auto_upgrade.systemd_scope` to `"system"` only for an operator-managed system unit. The default is `"user"`. Set `service_name` to the exact unit name if it differs from `lyra-legatus.service`. The same scope applies to manual upgrade, rollback, and recovery. System scope allows `service status` and refuses `service install` and `uninstall`.
  - Keep the system unit's isolation and boot ordering. Use the installed launcher with `run --service-paths STATE CONFIG` and a service account with access to the source clone and private state. The coordinator checks the active unit's MainPID before switching. A non-root account needs a running user manager accessible from the service environment (including its runtime directory and lingering for unattended use). The detached helper runs there via `systemd-run --user`. Only an already-root system service uses the system manager for the helper.
  - Fetch, staging, verification and pointer writes run as the service account. For a non-root system service, authorize only the exact `systemctl restart -- UNIT` command for non-interactive sudo. Legatus calls `sudo -n` only for the restart and a read-only policy listing. Run `doctor` and `upgrade --status` as that account to see missing tools or a denied policy check. Listing permission cannot guarantee a restart will succeed. A failed restart restores the previous pointer.
- **Monotonic target & pin verification (`evaluate_target`, `prepare_target`):**
  - Requires exact `type(flag) is int and flag == 1` on `features.legatus_release`, a managed release install (`running_release() is not None`), `eligible is True`, `target_tag` matching `^live-[0-9]{8}-[A-Za-z0-9._-]+$` and `release.valid_tag()`, 40-hex `root_tree` / `legatus_tree`, `seat_epoch < legatus_epoch`, and strict monotonic `legatus_epoch > state["max_activated_epoch"]`.
  - When `fetch` is true, fetches strictly `refs/tags/<target_tag>:refs/tags/<target_tag>` (no `+`, `GIT_TERMINAL_PROMPT=0`, `stdin=DEVNULL`, timeout). A local tag already pointing at a different tree trips the target circuit breaker without overwriting the local tag.
  - Stages into `release/<tag>` and verifies `release.check_source()`, staged `legatus_tree == target.legatus_tree`, and `RELEASE_PROTOCOL >= max(1, min_protocol, running.protocol)` before making any pointer change.
- **Two-phase host-wide idle barrier & `claim_paused`:**
  - **Phase A:** background fetch + verify + stage without pausing turns. Hosts configured with `restart_mode: "stage_only"`, unmanaged source checkouts, or multi-service PID mismatches (validated on Windows with exact `--service-paths`, script path, user SID, and `Schedule` task-scheduler ancestry) stop at `"staged"`.
  - **Phase B:** requires every enabled session to remain idle (`phase == "idle"`, no active/busy turn, no `recovery`, `_claim_in_flight`, `_memory_sync_in_flight`, `_attachment_transfer_in_flight`, pending `usage_outbox` rows, progress/steer/model-switch/compaction/local activity, open canaries, `canary.lock`, or `manage.lock`; offline sessions in restart backoff without pending recovery count as idle) continuously across `quiet + jitter` (`required: true` caps quiet base at `min(quiet_seconds, 120)` without bypassing the barrier). After checking `service_owns_pid`, Legatus engages `claim_paused` (30 s ceiling enforced independently of staging/backoff), drains any in-flight claim poll, re-checks idleness, and launches a detached OS switcher helper (`systemd-run` with the manager selected above on Linux, one-shot `<label>.upgrade` LaunchAgent on macOS `gui/<uid>`, or per-service `Lyra-Legatus-Upgrade-<SID>[-<hash>]` ScheduledTask on Windows with drain-scaled execution limit) bound via `--expected-activation`, `--switch-token`, and a unique `attempt_id`. Before writing pointers, `_apply-auto-upgrade` enters `manage.lock` and revalidates live socket `switch_authorized` (rechecking latest check-in, exact target, activation, idle state, and monotonic pause deadline even while `manage.lock` is held) without ever clearing another attempt's state on abort.
- **Rollback, startup watchdog, probation & circuit breaker (`auto-upgrade.json`):**
  - The detached helper acquires `manage.lock` and calls `release.change(..., upgrade=True)` (30 s `is_serving()` verification and automatic restore on timeout/error). `LAUNCHER` arms a 45 s startup watchdog (`before_restart` pointer restore + `blocked_targets["<tag>:<root_tree>"]` + failure increment on startup crash/timeout) cancelled on `announce_serving()`, which finalizes `before_restart` in-process from the verified serving identity (skipping `manage.lock` unless an unlocked `active.json` read confirms matching `before_restart`, retaining the locked ACL-verified recheck when pending, persisting `manual_rollback` before clearing `rolling_back` pointers, and retrying across `tick()` if contended) and schedules async cleanup of confirmed-stale helpers only.
  - After startup serving, the host enters timed probation (`probation_seconds` + at least one session check-in; a crash/reboot back into the new tag with `boot_count >= 2` persists `rollback_pending` before verifying `previous` against recorded `from_tag`/`from_tree` plus `release.verify_at()` under `manage.lock` and restoring `previous`, preserving the running release and entering `probation_rollback_unavailable` without setting `stop_event` if missing/invalid/mismatched, and recording the failed target block exactly once before clearing `upgrade_attempt`). Completing probation advances `max_activated_epoch`, resets `consecutive_failures`, and prunes old read-only/sealed `release/<tag>` directories outside the locked `{running, active, previous, before_restart, staged}` set. Two consecutive failures auto-pause auto-upgrade (`legatus upgrade --clear-blocked` re-enables; manual `legatus upgrade --rollback` uses the configured `service_name` and persists `manual_rollback` before clearing `before_restart`). `legatus upgrade --status` reports current pointer/probation/block state, and `legatus doctor` includes a strictly read-only `auto-upgrade` health check.

## 29. Read-only `host.json` configuration visibility (Task #369 Part B)

Task #369 adds strictly read-only visibility into each session's loaded `host.json` policy and runtime configuration. There are no remote configuration write endpoints, no `remote-overrides.json`, and no remote approval flows.

- **Policy provenance (`config.py`, `host_config_snapshot.py`):**
  - `config.validate()` records per-key provenance (`session`, `host`, `provider`, or `default`) in private `_host_config_meta` for `permission_policy`, `teammate_policy`, `guest_policy` (host-level only), `allow_bypass` (strict bool), `teammate_unrestricted`, `shell_tool`, and `full_access_senders` (validated subset of `["owner", "agent"]`, never handles or principal IDs).
  - Effective ceilings (`owner`, `agent`, `system`, `guest`) are computed through the single `policy.turn_policy(cfg, ...)` implementation (re-exported by `session.py`).
- **Allowlisted snapshot (`format_version: 1`, `<= 4,096` UTF-8 bytes):**
  - **Guest isolation:** `guest_turns`, `guest_tool_mode` (`"none"`), `guest_backend` (`"claude"`, `"openai_local"`, or `"none"`), `guest_widget_actions`, `guest_quarantined`, and `enforces_read_permission`.
  - **Runtime & operations:** normalized `provider`, `provider_kind`, `command_basename` (recognized stem allowlist with `"Custom"` fallback; no full paths, `/`, `\`, or `@`), `cli_version` (sanitized version token or `null`), `model` (recognized alias/family plus bounded numeric/version/known-variant token allowlist with `"Custom"` / `"Unknown"` fallback; no free-form suffixes, `/`, `\`, `@`, or `:`), canonical `effort`, `attached`, `auto_upgrade_enabled`, `restart_mode`, `max_turn_seconds` (any `int >= 60`, matching `config.py`), `request_timeout_seconds`, `auto_compact_pct`, and `guardrail_enabled`.
  - **Strict workspace privacy:** emits only `{configured, shared, protected_dirs_count, allowed_read_roots_count}`. Raw workspace basenames, paths, secrets, API keys, tokens, `env`, and `argv` are never included.
  - **Provenance & fingerprints:** includes `loaded_at`, `changed_since_load` (lightweight stat comparison bound via `os.fstat()` to the opened `host.json` handle without rereading contents), an 8-char SHA-256 `fingerprint` of the sanitized canonical snapshot, and a separate 8-char `host_fingerprint` computed strictly over shared host-level settings (excluding session model/effort/attachment/session overrides).
- **Check-in transport (`session.py`, `host.py`):**
  - Sends full `host_config` at startup (and after `restart_provider()`), whenever `fingerprint` changes, or whenever the prior check-in response set `host_config_needed: true` even with an unchanged fingerprint.
  - Steady-state heartbeats send only `host_config_fingerprint` and `host_config_host_fingerprint`.
  - Snapshot failures log a warning without breaking heartbeats, and pre-v53 servers safely ignore the optional fields.
  - Release sequencing: Part B ships after Part A (Schema v53 server support and Owner-only `GET /api/v1/admin/connectors` projection).

## 30. A running tool is not a silent provider (Task #487)

A command that runs for 20 minutes sends nothing until it ends. Every silence check used to read that as a hung provider.

- **One rule (`guardrails.py`):** `ActiveTools` keeps the tools that have started and not ended, from the normalized events `tool.started`, `tool.finished` and a denied `approval.decided`. `unexplained_silence()` says how much of the silence the running tools do not explain. All limits compare with that number:
  - the four adapters' `stalled` (10 minutes, the "No ACP update for 10 minutes" note);
  - `SilenceGuard` (alert after 15 minutes, stop after 30);
  - `TurnGuardrail` B3 (idle local slot) with its probe, and the fallback after a Senator's triage. At the context ceiling (B1b and the fallback), time in which only a tool worked is taken out.
- **After the tool:** its end is a provider event, so all limits start again in full.
- **A lost end:** some providers may never report the end of a tool. A running tool therefore explains at most `watchdog_silence_tool_seconds` of silence (default 7200, `null` for no limit). Then the normal limits start: note after 2 h 10 min, alert after 2 h 15 min, stop after 2 h 30 min. The alert names these moved limits and how long the tool has been open. A new turn, the end of a turn and an error forget all tools.
- **Steps that wait for the provider explain nothing** (tag `provider`): Claude's `Task` / `Agent` and hosted `server_tool_use`, Codex `webSearch` and `imageGeneration`. A Claude sub-agent is judged by the tools it runs itself, which arrive with their own ids. Waiting for Codex sub-agents (`collab_wait`) still has no limit.
- **Approvals:** every adapter answers a permission request at once, so an open tool never waits for a person.
- **Unchanged:** `max_turn_seconds`, repeated-tool detection (B2), repeated readings at the context ceiling (B1), and all limits when no tool runs.
- **The board during a long tool:** the server calls a card stale after 5 minutes without progress, and closes it after 30. While a tool explains the silence, the session sends the same card again every 120 s (`WORKING_REFRESH_SECONDS`). A silent provider without a tool gets no such refresh, so the board still says "No update for N min".
- **A report without news** (stall note, refresh) carries the steps last sent and the Owner's steps. It never sends an empty list.
- **Triage:** the Senator's snapshot has `tool_running_sec` and says that silence is normal while a tool runs.
- **Tests:** `test_legatus_long_tools.py`.
