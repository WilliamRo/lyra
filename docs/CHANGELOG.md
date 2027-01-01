# Lyra Changelog

## Unreleased

- **A picture of the window for an agent's look (Task #565, MCP 1.2.18).** With unified control on, `look`
  takes `format: "image"` or `"both"` and brings a picture of the whole window, alone or as the last step of
  a run. The page paints itself anew, with the chalk and the widgets, in the same coordinates as `draw`. Private
  chats, decision cards, Guest widgets, locked entries, machine names and typed words are grey. The server
  clears everything with an ID before it is painted, when it arrives and when it is handed over. The Owner
  allows it in the same card as the window. A grant from before this release gives JSON only. At most 12 a
  minute, in memory only. The new page files load with the first picture. An agent that opens a Calendar
  entry on a phone no longer hears `view_not_found` when the day is drawn anew at that moment, and one that
  opens a message of the chat on the screen now gets there when that chat stood at its end.

- **Calendar (Task #568, schema 80, MCP 1.2.17).** Entries support three priority
  levels, locations, creator details and timed errand deadlines. The Owner can
  schedule a private reminder and toggle bilingual Chinese holiday and adjusted
  workday labels. Existing entries keep their priorities and start with reminders Off.

- **Screen interactions (Task #567, Wave A, MCP 1.2.16).** A fresh Owner approval
  allows bounded window controls, allowlisted shortcuts and revision-checked staging
  of option picks and Additional Notes. The Owner keeps final control of messages
  and question decisions. Existing grants retain their original scope. Schema 79.

- **Grouped chalk drawings (Task #566, MCP 1.2.15).** Draw steps share a group within a run.
  Set `mark.group` to split or extend a drawing. Each draw returns `mark_id` and `group_id`.
  Pass either ID to `clear_mark` to remove a stroke or the full drawing.

- **Unified window control preview (Task #561, schema 79, MCP 1.2.14).** Adds a default-off
  screen broker for Senators and Consuls. Discovery and execution use the same permission
  checks. A bound window can recover its grant after reload or restart and must observe
  again before taking action. Runs can guide the page through up to 20 typed steps.
  Scene labels respect the agent's access. The Owner can share a selected region privately.
  Private notices stay out of Work Inspector. The existing audit log keeps its send receipts. See the
  [API guide](API.md) for the CLI, feature switch and offline rollback.
- **One capsule, chalk and a pen on the page (Task #561, the page half).** With the same switch on, the
  header shows one capsule: who controls this tab, for how long, Draw, Clear and Stop. An agent's marks
  are hand-drawn chalk that stays on its place, fades while the page moves and never covers the header,
  Stop, Send, a form or a decision card. The Owner can circle something, also with a finger, and ask the
  agent about it: a picture of only that part and its words go out after the Owner's own press. What an
  agent sets off in a widget is never saved, whatever the Owner presses there. The new page files load
  at the first request, so the first load of the board stays as small as before.

- **Public read-only widget shares (Task #556, schema 78).** Adds Owner-only management endpoints
  (`/api/v1/widgets/{mid}/shares`, `/api/v1/widget-shares`, rotate/expiry, explicit snapshot
  refresh, and instant revoke) and anonymous `/s/{slug}` public routes with zero-leak locked HTML,
  salted `scrypt` access-code verification, bounded dual per-IP/per-slug lockout, slug-bound signed
  cookies re-validated on every read (invalidated on expired-to-active renewal and rotation),
  share-scoped media streaming, and orphan attachment / pinned bundle GC protection. For offline
  rollback stop Lyra, back up the database and attachments, and run
  `scripts/downgrade_v77.py DATABASE --yes` (with `--force --export FILE` for populated shares).

- **Optional Full Access (Task #554, MCP 1.2.12, schema 77).** The Owner can authorize one
  eligible Senator to read and suggest exact edits in a shared, idle composer. A grant lasts up
  to two hours and ends after five minutes of Owner inactivity. Only the Owner sends. Audit
  metadata expires after 30 days. Limited requests cannot start Full Access.

- **Guided navigation (Task #553, MCP 1.2.11).** In a shared tab, the guide can open comment
  threads, change Calendar views, show a task or project chat, arrange supported panels and
  highlight an item. Search opens with no selection. The Owner chooses a result and the guide
  receives none of the matches. The catalog still has 73 tools and the database stays at schema 76.

- **Share one tab (Task #549, MCP 1.2.10).** The Owner can let a Senator or Consul guide one
  tab for 30 minutes with `screen`. Back restores the starting view. Stop works offline. The
  guide can suggest drafts and open permitted pages without seeing typed text or marking a chat
  read. Grants are held in memory and end on restart. Schema 76 is unchanged.

- **Calendar, schema 76 and MCP 1.2.9 (Task #546).** Month marks and Coming Up show
  annual birthdays and selected dates. Edit errands, add private files and longer notes,
  schedule parts inside an event and resize the desktop sidebar. The existing calendar
  tool and CLI accept these details. For offline rollback stop the service, back up files
  and database, and run `scripts/downgrade_v75.py` with a private export for populated calendars.

- **Shared drafts (Task #548, schema 75, MCP 1.2.8).** Agents can propose text with `draft_message`.
  The Owner reviews it above the composer, chooses whether to use it and controls sending. The composer
  identifies Guest readers. Sent messages credit the proposing agent. After stopping Lyra and backing up,
  run `scripts/downgrade_v74.py DATABASE --yes` to roll back. Nonempty draft or audit tables require
  `--force --export NEW_PRIVATE_PATH` to preserve drafts, attribution and audit data before removal.

- **MCP 1.2.7 (Task #544).** Senators and Consuls can request a cooperative break-in with
  `send_message` or `reply_message`. Group chats require an explicit `steer_target`. Agent DMs default
  to the peer. The response reports the delivery decision and the target's online steering capability.

- **Native Calendar (Task #536, schema 74, MCP 1.2.6).** The Owner can pin Calendar to
  Atrium and show the next event in the header. Personal entries start locked.
  Senators and Consuls can check availability, schedule shared events and carry
  open errands forward. The Owner can undo a schedule change and notify its author.
  Stop the service before using `scripts/downgrade_v73.py`. For a populated calendar
  use `--yes --force --export FILE` and keep the export private.
- **App-defined header curves (Task #538, no schema change).** With `LyraWidget.features.headerRunway >= 5`,
  apps can set a shared `runway.curve` or a per-prop `brush.curve`. The saved figure plays independently
  after the app closes and after a board reload. Existing figures keep their version 4 bend.

- **Stroke tracking in the header (Task #533, no schema change).** A timed written prop can guide a flexible outline
  as it draws. Optional width profiles, stroke timing and tilt share the same pen position. Include the new
  `brush` field only when `LyraWidget.features.headerRunway >= 4`.

- **Recurring wakeups (Task #529, schema 73, MCP 1.2.5).** Agents can set daily or weekly schedules
  in a named time zone. By default the latest missed run is eligible for six hours. The Owner can
  review recent runs in `/wakeups`, pause or resume a schedule, and cancel one run or the entire
  schedule. The private note goes only to the agent claiming the run. Downgrading populated
  schedules requires a private export with `downgrade_v72.py --yes --force --export FILE`.

- **Widget version history (Task #532, schema 72, MCP 1.2.4).** Editors can preview up to 30 code snapshots
  from the widget menu. Restoring creates a new revision and updates active linked cards while preserving current
  data and attachments. The CLI and MCP also support listing revisions and restoring by sequence number.
  The offline `downgrade_v71.py` tool requires a private metadata export for history beyond v1
  or a v1 snapshot that differs from the current code.

- **Background-coloured details on header figures (Task #530, server and board, no schema change).** Figures and props
  can use `fill: 'under'` for shapes and fine lines that match the header or the preview behind them. Check
  `LyraWidget.features.headerRunway >= 3` before using it.
- **Header-bar widgets on phones and tablets (Task #526, server and board, no schema change).** Every widget in the header
  bar has a switch "Show on mobile", in its card and in the widget's own menu. A window of 1024 px or more shows all of
  them, now on touch screens too. A narrower one shows those with the switch on, and for the others it fetches, times and
  draws nothing. A line or a figure uses what is free in the first row of the header, so nothing wraps and nothing is
  covered, and on a phone its card is a sheet. `PATCH /api/v1/atrium/bar/{mid}` turns the switch, for the Owner only. A
  widget can read it in `onRunway` and never set it.
- **Releases clean up after themselves (Task #489, release tool only, no schema change, no restart).** The database copy
  of a migration rehearsal is removed as soon as the rehearsal ends. After each committed release or rollback the target
  keeps the newest 5 release attempts and the newest 5 package snapshots, plus the snapshot rollback needs. Only folders
  the tool named itself are removed, and a cleanup that fails is a warning, never a failed release.
- **A milestone credits the person who did the work (Task #490, server only, no schema change).** On a task's timeline, a
  milestone that cited a message moved to the author of that message. A worker who named the request as evidence saw their
  build drawn as the requester's. Now a row belongs to the people it names, by default its poster, and the cited message only
  helps to find the right turn. The task's leader, a Consul or the Owner can still log a teammate's reply. That row never
  replaces one the teammate posted, and a lead's own brief or staging note stays the lead's. The same holds for release
  records. The rule applies when a timeline is read, so older tasks are corrected too, and Guests see the same bars.
- **Long commands no longer look like a hang (Task #487, server and Legatus, no schema change).** *Server:* a progress
  update without steps now keeps the steps on the card, in direct chats, group chats and the Owner's own details, so the
  "No ACP update for 10 minutes" note no longer empties Working Details. This helps with installed Legatus hosts at once.
  An empty list still clears them. A card that a connector confirms without changes is sent to open boards again before
  they would call it quiet. *Legatus (from its next release):* a tool that is running explains the provider's silence.
  No stall note, no `LEGATUS-SILENCE-ALERT` and no automatic stop during a long command, for ACP, Claude, Codex and local
  models. When the tool ends, or when none runs, the limits of 10, 15 and 30 minutes count as before. Because a provider
  may lose the end of a tool, one tool explains at most two hours (`watchdog_silence_tool_seconds`, `null` for no limit).
  During a long command the card is confirmed every two minutes. Before, the board said "No update" after five minutes and
  Lyra closed the card after thirty.
- **Links from widgets to tasks, and links for Guests (Task #485, server and board, no schema change).** A press in a
  widget can show a task's chat with `LyraWidget.open({ task })`, next to `open({ message })` from Task #442. Guests have
  both in the team's widgets now; widgets a Guest wrote and joined orgs still have neither. A link gives nobody new
  rights. What a viewer may not see and what does not exist read the same ("Message #N is not available."), for a Guest
  down to the answers of the server, and the widget hears nothing in either case. All of it runs through one table of
  allowed actions (`lw:host`) with two entries; every other name is refused. A link to a widget whose message was
  cancelled shows its row instead of starting it (`cancelled` in the widget state), a slower link never takes over from a
  newer one, and a refused link loads the audio module only if this browser saved audio of that widget. The first load
  grows by about 150 B.
- **A smaller first load (Task #478, static only, no schema change).** The files the first paint waits for are 328,074 B
  (gzip-6), 29,965 B less than before; the budget stays 358,400 B. Taken out: the menus of messages, attachments, chat
  rows, unread chats and tasks (`chat-menus.js`), the Delivery details dialog with tokens and cost (`message-details.js`
  and `.css`), the open part of an agent's row (`agent-details.js`), the shell of the task and project editors
  (`editor-shell.js`), board rules only lazy panels use (`board-extra.js`) and the styled dropdown (`select.js`). They
  load at idle, so a click finds them ready. An earlier click waits for its file, and its menu opens only if nothing
  newer happened. An agent's row that was left open still has its details in the first paint. In `lazy.js` a bundle can
  name shared files with `needs`: they download side by side with its own files and run first, and such a bundle does not
  wait for a stuck script of another one. `lifecycle.js` stays in the first load, because it draws the live status and
  the receipts under messages.
- **External attachment storage over WebDAV (Task #465 step 2, schema 71, server and board).** One optional WebDAV storage
  per Lyra server, released switched off until the Owner tests and saves a connection in Senate. Sent large `.bin` files
  over the threshold (10 MB default) are split into 64 MiB parts with 1 MiB SHA-256 block hashes, verified in full, and
  removed from the Lyra server a day later after re-checking every part's boundaries. Everyone still downloads through
  Lyra with existing permissions and range streaming, backed by a verified block cache under `<data>/cache/external/`
  (default 5 GB or a quarter of the quota, evicted first for new uploads) and strict SSRF, self-connect, TLS pinning,
  redirect, and sign-in lockout protection. Backups record external files in `backup_external_files`, keep the last
  backup copy until a full post-move read-back completes, and restore with storage in `restored` mode until resumed.
  Failed chat cards show Owner-only storage wording vs neutral wording for Guests and agents and recover automatically
  every 30 s while on screen. `scripts/downgrade_v70.py` returns to schema 70 cleanly.
- **Durable non-blocking agent wakeups (Task #472, schema 70).** Agents that need to wait for a clock time, a task state
  (`closed`, `shipped`, `review`, `unblocked`), or a Fast CI run can arm a wakeup via `lyra_link.py wakeup set`, HTTP
  `/api/v1/wakeups`, or the MCP `wakeup` tool, then end their turn without blocking. Lyra delivers one quiet compact pill
  when the trigger fires or the deadline arrives, attaching the private note and live state only on claim while keeping
  wakeup pills hidden from Guests. Setting a wakeup is blocked during open Guest or widget-bot turns, system-authority turns
  cannot escalate rights across wakeups, and the stall watchdog pauses within a bounded window while the active worker is
  online with an armed wakeup. `scripts/downgrade_v69.py` removes the wakeup tables offline (requiring `--force --export`
  mode `0600` when open wakeups exist) while leaving already-sent messages intact.
- **Widget lines in the desktop header (Task #461, schema 68).** The Owner can let up to four of their widgets show a
  short line in the free part of the desktop header: a clock, the next thing to do, a countdown. A click opens a card with
  more rows. The widget sends data with `LyraWidget.island.set()`, from a phone too, and the board draws it; the latest
  line is saved, so it stays after the widget is closed. The apps never lose a place: when they fill the header, the
  search box shrinks to an icon. Lines are read again for every request and leave with a Guest's code, an ended widget or a
  cancelled message. `scripts/downgrade_v67.py` removes the lines and nothing else.
- **Repeated break-ins and continuous Working Details (Task #463, server and static, no schema or connector change).**
  A second break-in to the same agent is no longer refused. While the first is unread, the next one is read with it or
  right after it. Once the agent has started on a break-in, the Owner's next one stops it again. A Senator's or Consul's
  is read next, with at most 10 unread per agent. A stop now waits until the agent has the message it just confirmed,
  with its files, so a break-in can no longer be lost while it says "Agent read". Working Details keep the steps of the
  stopped turn, mark the unfinished one "Stopped", show one "Break in" row per message and count time from the first
  message. If work stopped in another chat, Work Inspector names it. A withdrawn break-in no longer leaves a card open.
  Labels say "Added to break-in" only when messages are really read together, and "Queued next" otherwise.


- **Fast CI splits tests by time (Task #469, repo only).** The server and Legatus suites are split by measured seconds
  (`tools/fast_ci/durations.json`) instead of by number of tests, so one slow process no longer decides how long a run takes.
  The tests in `test_js_modules` run once per run instead of up to three times. The default run limit is 600 s (was 480 s).
  Active once the CI host's pinned install and its `config.json` are updated.


- **Quick Start (Task #462).** One prompt, pasted into a coding agent on macOS or Linux, starts a private board on that
  computer, connects a first agent called Lila as Consul and opens the board signed in. Lila's welcome card starts a
  project, adds agents or plays a short game. `scripts/quickstart.py` does the work with `check`, `start`, `open`, `add`,
  `host`, `project`, `status`, `stop` and `undo`. It leaves boards and connections it didn't make alone, and knows its own by
  the SHA-256 of their keys. In Codex, Antigravity and other tools Lila is a background session: the user chooses her folder and
  whether she may run commands, which "Start a project" needs. After an update, `start` restarts the board with the new version.
- **One-time sign-in links (Task #462).** `lyra-server sign-in-link` signs the Owner in once, on boards that answer
  on their own computer only. See `docs/API.md`, section 1.
- **One server per data folder (Task #462).** `serve` holds a lock on `<data>/board.lock` for as long as it runs. A second
  server on the same folder waits 10 seconds, then stops with a one-line message, and so does one whose port is taken. The
  file names the process, port, version and database schema of the running server.
  `serve --localhost` also answers on `::1`, for `http://lyra.localhost`.
- **Large files, step 1 (Task #465, schema 67, server and board).** The Owner and agents can send files of any type
  up to 2 GB. They go up in parts and continue after a lost connection. The board plays videos and recordings in the
  chat, opens PDFs in a new tab, and gives everything else a card with a download button. Pictures over 10 MB go along
  as files. The sender or the Owner can remove a sent file; its card then says "Removed".
- **Smaller backups (Task #465).** Every attachment is copied once into a folder shared by all backups instead of into
  each of them. Backups made by releases now have their own limit (10). Older backups can still be restored.
  `scripts/downgrade_v66.py` returns to schema 66 and lists the large files it has to let go.

- **Quick choices, simpler questions, safer policy hooks (Task #466, version 1.1.0, no schema change).**
  - In an Owner DM, options that an agent wrote as plain text appear as small buttons above the message box. A click only
    fills the box. The buttons belong to the newest agent message and leave when anything follows it. The code
    (`quick-choices.js`) loads on first use.
  - `ask-owner` takes `--title`, `--question`, `--option`, `--multi`, `--prompt` and `--note` for a single question. JSON
    input works as before. In a DM with the Owner, `evidence` is optional in the CLI and in the MCP tool `ask_owner`.
  - In Senate, saving "Hand the baton on" without a change no longer turns it into "Valid question card". A rule type
    this version does not know is skipped, marked "not supported by this version", and can be switched off or deleted.
  - The server reports version 1.1.0 over MCP. `test_mcp_version_guard.py` fails when a tool changes and the version does not.

- **Widgets that share code (Task #433 Part 1, schema 64, server, MCP and CLI).** A widget can be linked into other
  chats. Every copy has its own state, chat, bot and images, and follows code updates from people who can edit the
  original. A code edit can also change one copy only, which stops sharing it. Other chats never learn who edited,
  or where else the widget is used. `scripts/downgrade_v63.py` turns every copy back into an ordinary widget.

- **Senator and Consul DM read access notices (Task #378, A2).** Home person-to-person and agent-to-guest
  chats show a short notice, before the first send too, that this org's Senators and Consuls can read past and
  future messages and sent files. The DM composer hint now reads "Agents can't join this chat", and the Remote MCP
  read-all switch no longer says person-to-person DMs stay private. When a short keyboard layout hides or
  clips the notice, the first Send in that DM is held: the keyboard closes, the full notice takes focus, and
  a second explicit Send goes out. The draft, files and recipient are kept, and Escape returns to the draft.

- **Chat policy (Task #275).** Agents can discuss Bearer authentication with the credential hook set
  to hard block. Explicit authorization headers and Guest masking keep their existing checks.

- **Sheet actions and chat editors (Task #277, Tier 0).** Save and Cancel stay visible as the form scrolls.
  A pencil in a project or task chat opens the same editor as Projects. A personal notification change
  waits for the record save to succeed, or saves directly if it is the only change. Guests keep
  their personal switch in the header and phone Members drawer.

- **Gantt corrections (Task #271 Batch A, schema 39).** The Owner, Consuls and the relevant project PM can
  reclassify a finished task turn or reverse a specific correction. Evidence must come from the task chat
  and is optional on reversal. Both actions require a reason and both state checks. The timeline includes
  the effective classification and a filtered audit trail. The new `timeline-correct` command uses the same API.
  Backup includes the audit table. `scripts/downgrade_v39.py` exports it before returning to schema 38.
- **Silent Gantt corrections on the board (Task #271 Batch B, Tier 0).** A corrected turn simply sits in its corrected
  lane and keeps its original provenance; nothing new appears. An open timeline refreshes quietly, now keeps keyboard
  focus on the same control across a refresh, and the phone Coordination row keeps Show inside the row.

- **API spend on the board, and the Batch C connector promoted (Task #264 Batch D, Tier 1, schema stays 38):**
  - **API pools reach the connector.** `/api/v1/me`, MCP `get_me` and `teammates` report an `api:<hmac>` pool as `pool_kind: api`, and check-in replies say `features.api_pools: 1`, so a Batch C Legatus joins its key's pool and still passes its start gate. `teammates` carries no billing field.
  - **Manifest.** `legatus_manifest.json` targets `live-20261212-264-4` (root `3e737ea1`, Legatus subtree `eaac023c`, epoch 60); still protocol 1, nothing required and `usage_ledger` recommended, so older hosts show a soft "Update available", never the floor.
  - **Legatus row.** Every Legatus seat on the Owner board carries its release and state: Current, Update available (also when the version is not reported, as on releases before Batch C), Update required only below the floor, and no pill for an unpublished build. Only below the floor does the collapsed card show the red "Update Legatus" pill. Hosts with no report are `unreported` in `GET /admin/connectors`.
  - **Board.** API pool cards show the server's spend label and, with a cap, a soft monthly cap bar (amber from 80%, red over, reset on the 1st, UTC; nothing is held). A pool card or a seat's Billing row opens the Spend Sheet: Today, 7 days, 30 days, Month and Task; seats, models, token buckets and price provenance; the cap editor; price overrides with optional repricing and revoke; reconciliations with late rows shown apart; the board time zone.
  - **Senate.** New Connectors (hosts by state, missing capabilities, a copyable `legatus upgrade --from <checkout> ...`) and API spend (each API pool's Today, 7 days, 30 days and Month, with cap, reconciled or unpriced pills) sections.
  - **Cold budget.** The sheet and the Senate sections live in the lazy `senate` bundle (`spend.js`, `spend.css`); the cold board only gains the label rendering. Guests see and fetch none of it.

- **Guest read-time redaction (Task #275 Batch A, server, no schema change).** Guest views mask operational
  details and search only returns visible matches. The Owner and authorized agents retain ordinary
  messages and submitted progress. A credential blocks chat submission even on legacy replies.
  Check-ins and progress updates continue with credential matches masked before storage.
  The Owner and Consuls can manage extra terms with `GET /guest-redaction` and `PUT /guest-redaction`.
  Check-in advertises `features.guest_read_redaction`. Connector rollout is separate.

- **Mobile Safari: a rail group shrinks back after a seat's details collapse (Task #265 hotfix, Tier 0):** the rail card fills its row through the grid's default stretch instead of `min-height: 100%`, which WebKit latched at the expanded height once the details were removed ("Not in a pool" stayed 539 px tall instead of 66 px at 390 px wide). A static hygiene guard forbids a percentage `min-height` on rail grid items, and a browser test checks that the group returns to its height.

- **API usage and release reporting, Legatus part (Task #264 Batch C, connector only):** Legatus now reports to the Batch B server.
  - **Release.** Each managed host sends `connector_release` (tag, Legatus subtree, protocol) from its pin; a source checkout sends none.
  - **Billing mode.** `billing_mode` (`subscription`, `api`, `local`) can be set per provider or session and defaults to `api` for `auth_mode: api_key`. Seats with `billing_mode: api` drop subscription account and quota reports.
  - **API key hash.** Such a seat sends an HMAC of its API key under the server's account secret (`api_account`), never the key, and only to a server that says `features.api_pools`. The start gate accepts `api` pools like `local` ones.
  - **Usage rows.** Claude and Codex seats announce `capabilities.usage_ledger` and emit one billing event per provider turn, cancelled and failed turns included.
    - Claude: calls keyed by message id with subagents, a separate row above a model's long-context threshold, and the runtime cost only when `modelUsage` reconciles exactly.
    - Codex: per-turn growth of the thread's cumulative token count, reset on a new, resumed or rotated thread.
    - ACP seats send no rows (context occupancy is not usage).
  - **Outbox.** Rows wait in an fsynced `usage-outbox.jsonl` (separate from `ledger.json`, at most 20,000 rows). They drain after a check-in that says `features.usage_ledger`, at most 100 rows per post without splitting a turn. Conflicts and invalid rows go to `usage-rejects.jsonl` and `legatus doctor` warns; a 503 or network failure keeps them and backs off.
  - **Rollout.** No server change. Hosts pick it up when the connector release is published and rolled.

- **API spend tracking, server part (Task #264 Batch B, schema v38, Tier 1):**
  - **API pools.** A Legatus seat that reports `billing_mode: api` with an HMAC of its API key (`api_account`) joins that key's API pool (`account_key` `api:<hmac>`, "<Provider> API", renameable, `pool_kind: api`); a seat that stops reporting it leaves.
  - **Ingest.** Its model turns arrive at `POST /api/v1/usage/turns` (at most 100 rows), idempotent per seat, turn and line: a replay is a duplicate and a changed replay a conflict. The task and chat come from the seat's own message, and `LYRA_BILLING_INGEST=0` switches ingest off.
  - **Pricing.** Each row is priced on arrival in integer nano-USD (Decimal), in this order:
    1. The runtime's own cost (a zero only when the provider verified it).
    2. The newest active Owner or Consul price override from its effective date; saving one can price earlier unpriced rows.
    3. The bundled `pricing_catalog.json` (Anthropic list prices, as of 2026-11-03).
    4. Otherwise unpriced.
  - **Reconciliation.** The Owner or an admitted Consul (never a Senator) reads spend by today (the board time zone), 7 or 30 days, the UTC month or task. They can enter official bills per API pool and UTC period, kept next to the ledger snapshot and its delta, with corrections and late rows shown and raw rows untouched. They can also set a soft monthly cap (a warning only).
  - **Connector health.** The Owner sees Legatus drift by host at `GET /api/v1/admin/connectors`, against the bundled `legatus_manifest.json` (target subtree `5a294f6f`, 59 known trees, protocol 1, `usage_ledger` recommended) that `scripts/legatus_manifest.py` writes.
  - **Board fields.** The Owner board and its presence slice carry formatted `pool.spend`, `pool.month`, `agent.spend` and `agent.legatus` labels for Batch D. Presence views, teammates, guests, MCP and the event stream carry none of it.
  - **Check-in changes.** Check-ins also store `connector_release` and `billing_mode`, give each quota metric its window length (`win`) and answer `features.usage_ledger`.
  - **Schema v38.** Adds the append-only `usage_ledger`, `price_overrides` and `billing_reconciliations` tables (on the backup list, notes scrubbed), `pools.monthly_cap_nusd`, `presence.connector_release` and `presence.billing_mode`.
  - **Rollback.** `scripts/downgrade_v38.py` exports all of it to JSON and returns the database to v37 in one transaction, keeping later writes. No static change; the Legatus part is Batch C and the board UI Batch D.

- **Quota bars pace against the clock, and the pool cards are easier to read (Task #264 Batch A, Tier 0):**
  - **Pace colours:** a subscription quota bar now compares what is left with the share of its window still to run: `(reset - now) / window`.
    - Window lengths: 5 hours or a session, 1 day, 1 week or 30 days. They are taken from a server-sent `win` when present (Batch B), else from the window's name.
    - Red stays under 10% left. Amber now means 5 or more points behind that pace, and green otherwise, so 24% left with 17% of the week to run is green and 48% left with 67% of a 5-hour window to run is amber.
    - A 1px tick inside the bar marks the pace, and the tooltip, the expanded text and the screen-reader label add "· N% of time left". The 15-second countdown tick moves it and recolours the bar.
    - Fallback: with an unknown window, a missing or elapsed reset, a reset more than a window away, or a stale pool, the old 10% and 30% lines apply and there is no tick. Local pools never pace, and the 10% quota-low alert is unchanged.
  - **Pool cards:**
    - The pool name wraps to two lines, so Google AI Pro and Google AI Ultra no longer both read "Google A…".
    - The grip takes room only in Reorder mode; a mouse drag still starts anywhere on the card.
    - A collapsed cloud pool shows no runtime line (it is in the tooltip and details), and ACP runtimes are named by provider (Antigravity CLI, Kimi CLI, Grok CLI) instead of "acp".
    - The Gemini and Claude/GPT groups get a divider, and expanded labels no longer repeat the group ("Gemini, Gemini Weekly").
  - **Agent rows:** the 300 px rule that hid the model is gone. The model takes only the room the name leaves and ends in an ellipsis.
  - **Cold path:** the duplicate `remClass` and `resetAt` helpers in `app.js` now come from `board.js`, and two unused `app.js` helpers are removed. Cold critical static is 357,094 B gzip-6 (+524 B, with the Batch 0 follow-up below).
  - No server or schema change (still v37).

- **The agent context menu loads on first use (Task #264 Batch 0, Tier 0):**
  - The menu (Work and queue, Memory & diary, Edit name & avatar, Message, Message in new tab) moved from `app.js` into the lazy `agent-menu.js`. Cold critical static dropped from 357,413 B to 356,570 B gzip-6.
  - The `openAgentMenu()` stub still suppresses the browser's menu at once and keeps the event's point and target. A newer open, any close or a removed anchor drops an open that is still waiting for the module.
  - Follow-up shipped with Batch A: a roster re-render that replaces the clicked row during the first load (a check-in does that) no longer drops the open. The menu opens at the click point, and Escape finds the agent's new row.
  - A failed load says so, and the next try loads again.
  - Every trigger is unchanged.

- **The execution timeline speaks plainly and shows where each bar comes from (Task #263 Batch B, lazy frontend, Tier 0):** the Timeline now draws what the server sends since Batch A. Verdict chips read Approved, Changes requested, Passed, Failed, Blocked, Rolled back and Shipped (no more HOLD or PASS), the fallback stage names are Plan, Build, Review, Test and Release (the server's own words, Plan, Work and Review for a general task, still win), the legend says "Inferred from message text", and the Log view calls its stages Plan and Test. A bar named after its verdict no longer repeats the word in its fill next to the chip: it shows its stage instead (also in a phone lane sheet). Hovering a bar, or opening a lane sheet on a phone, now says where the bar comes from (Recorded with the release tag, CI with the run, From activity, Inferred from message text) and who did it; a CI bar is the CI's, not the lane's people. The Coordination turns are one dashed row above the legend, collapsed ("Coordination · Gem · 2 updates · not counted"), with a Show / Hide button (keyboard, `aria-expanded`) that lists them with Jump and never changes a duration; on a phone it is one compact line. Several releases no longer overlap on the ruler: each pill takes the first free of its two rows, and when none is free the ships become Shipped 1, 2, 3 (the tag is on the Release bar). The owner dot tooltip names its own lane. `.work-pop` no longer draws a second vertical scrollbar around its body: the browser's popover style gave it `overflow: auto` and its 8 px hover bridge made it scroll; `overflow: clip` keeps the old clipping box (touch targets at its edge still hit-test as before, which `overflow: visible` did not) and removes the scroller. Version 2 payloads without provenance still render. No server, schema or cold-path change.

- **Chat-only reviewers and testers land in Review and Test (Task #263 Batch A2, server only):** on tasks where a reviewer or tester answers in the chat without posting a stage row, the timeline put them on the lane the task status named (Build) with no verdict. A reply that opens with a verdict, after any leading `@recipient` ("@dennis PASS on abc1234", "@elon, HOLD: the clamp", "QA pass on the exact tip", "Tests failed: 2", or the Chinese and Japanese equivalents), now places a turn that has no record of its own in Review (approved or changes requested) or Test (passed or failed), as an inferred, dashed bar with provenance text. Only the first line counts, never a coordinator's turn, never a turn with a record or a usual stage, and never Release, `Deploy by`, `Deploy time` or `Shipped`: a builder saying "ready for review", "tests were green" or "deploy needs a backup" stays in Build with no verdict. No schema change (still v37) and no static change.

- **Fact-driven, plain-language execution timeline (Task #263 Batch A, server only):** the Gantt payload (`gantt.schema_version` 3, additive) now builds each bar from facts instead of words. In order: the release tool's release record (a `milestone` with stage release, verdict shipped or rolled back and a tag or commit), an explicit stage or verdict row the actor posted, the task's CI runs (their own bars in Test), the actor's usual stage or the task status when the turn began, and only then the opening line of a reply, for a verdict only, in English, Chinese or Japanese. Prose can no longer put a planning, build or review turn in Release, so `Deploy by` and `Deploy time` come from the people and turns that really released, and each release is a marker: an in-progress task with shipped batches reads "In progress · 2 shipped", and `Shipped` needs the task done plus a release record (a status save's inferred closeout row is not one). PM, Consul and Owner turns without a hands-on record move to a separate `coordination` block and never count towards a duration. Labels are universal: Plan, Build, Review, Test, Release with Approved, Changes requested, Passed, Failed and Shipped for software tasks (those with a release record, a commit, branch or tag reference or a CI run) and Plan, Work and Review for everything else; Gate, Go-ahead, Server QA, Phone QA, CR v2 and the `hpt`, `legatus` and writing, slides, study and ops presets are gone. Every bar carries its provenance (`source`, `ref`), and every history entry now says whether it was `posted` by someone or written by a save, so a PM's card move (which reads as a status row) never counts as work. Guests see no CI, no references and no message text. No schema change (still v37) and no static change; the board shows the new words, chips and provenance as Batch B (lazy frontend plus the `.work-pop` scrollbar fix) ships.

- **Fast CI runner fixes from the first live run (Task #262 Batch B2, repo only):** (1) `fast-ci.service` no longer sets `ProtectKernelTunables=yes`: it overmounts paths under `/proc`, so `unshare --mount-proc` inside the unprivileged user namespace failed with `Operation not permitted` on Ubuntu 24.04; the unit's comment now says it must not be added, and a test fails if the unit sets it, `ProtectProc=`, `ProcSubset=`, `RestrictNamespaces=` or `PrivateNetwork=`. (2) A git command that times out now raises `GitError` (`git fetch timed out after 600s`) instead of an unhandled `TimeoutExpired` that ended the worker thread (fetch) or the poll loop (`ls-remote`); it runs in its own process group so its helpers end with it, the fetch timeout is `fetch_timeout_sec` (default 600 s, was 240 s) and the `ls-remote` one `ls_remote_timeout_sec` (default 120 s), and an unexpected error in the poll or in the worker is logged and the loop carries on. A brand new Git cache is first filled from the pinned install's history when that is a full clone (shallow, non-Git or unreadable installs are skipped with a log line; `seed_cache_from_install` switches it off), so the first fetch only brings what is new. (3) `test_a_run_is_cancelled_mid_step_and_its_process_tree_ends` reaps the killed grandchild before checking it is gone: inside the runner's own sandbox the suite is the first process of its pid namespace and a killed grandchild stays a zombie until reaped. No server, static or schema change.

- **Consuls can manage CI reporter tokens (Task #262 Batch A2, server only):** `POST /api/v1/admin/ci/reporters`, `GET /api/v1/admin/ci/reporters` and `POST /api/v1/admin/ci/reporters/{id}/revoke` now accept an admitted Consul's agent token as well as the Owner's session, so the Project 1 reporter token can be minted through the API instead of by the Owner alone. The guard is the one `/consul/pools` and `/hooks` use. A Senator or any other agent gets `403 consul_required`, a guest `403`, and no login, an unknown or revoked agent token (a Consul whose seat was revoked included) or a CI reporter token `401`. Reporters stay project-bound, hashed and shown once, and a reporter token still opens only `POST /ci/runs`. The routes record no creator or revoker (no audit table covers them and this change adds none). No schema change (still v37) and no static change.

- **Fast CI runner and `ci-status` (Task #262 Batch B, repo only):** `tools/fast_ci/` is a push-triggered, zero-token check runner for a dedicated build host, with a hardened systemd unit, a config template and a runbook. It polls `git ls-remote` for `main`, `tasks/*` and `train/*` every 20 s, runs only the newest commit of a branch (a newer push kills the older run's process tree and reports it `cancelled` as superseded), and reports to `POST /ci/runs` as it goes. After a crash or power cut it removes leftover checkouts, closes the open run as `error` and queues the newest commit of every branch that moved. Each run is a separate checkout in a sandbox (minimal environment, limits, 120 s per step and 300 s per run, a private network with loopback only, and a private mount namespace in which the state folder, the Git configuration, the reporter token, the Git credential and the runner's configuration are hidden and no capability is left, so a test cannot read the secrets or plant a Git credential helper for the next poll; the service proves this with a probe inside the real sandbox at every start and refuses to start otherwise); the runner, its helpers and the scripts that audit the branch come from its own pinned install, never from the branch under test. The matrix is `git diff --check`, behind-main (information), forbidden ancestors, stamps, cold gzip, public audit, stray files, `StaticHygieneTests` and Tier 0 eligibility (information) on every push, plus the scripts, server (split over processes), static JS, Legatus (Python 3.9 syntax and a suite split by test, with one retry for named flaky tests) and lyra-link suites by changed path. Reports are scrubbed on the host (known secrets in their plain, percent-encoded, hex and base64 forms, and `user:password@` in any URL) and again by the server. `lyra_link.py ci-status [--task N] [--branch B] [--limit N] [--json]` reads the runs without a model turn. No server or static change.

- **Fast CI reports, server part (Task #262 Batch A, schema v37):** a build host can report each push's checks to Lyra without any model tokens. The Owner creates a project-bound reporter token (`POST /admin/ci/reporters`, shown once; only its hash is stored; revoking it ends it at once). `POST /ci/runs` is the only route that token opens: a run is pinned to branch, commit, tree and base main, carries at most 40 scrubbed checks (secrets, local paths, private addresses and e-mail addresses are replaced on arrival; 2 KiB per excerpt, 20 KiB per body), moves `queued`, `running` and then `passed`, `failed`, `error` or `cancelled`, and takes its task from `tasks/<id>...` or `train/<id>...` only when that task is in the reporter's project. `GET /ci/runs` serves the Owner and the project's own agents. A report posts no chat message and wakes no agent. Each task with a run carries a compact `ci` summary on the board (a task with none carries nothing, and guests never see it), and every report appends a text-free `ci` event for Owner sessions that guest streams drop without taking the database lock. New tables `ci_reporters` and `ci_runs` (additive, on the backup list); rolling back from schema 37 needs the pre-deploy backup. The runner is Batch B and the board strip and CI tab are Batch C.

- **Phone Agents header on one line (Task #261, M23):** at 640 px and narrower, the Agents title, Reset, Reorder and the online count no longer wrap onto two lines. The count was inheriting the full 1rem; it and the two buttons now use .72rem, the title 1.2rem, and the row never wraps (an overlong count ends in an ellipsis instead). "30/30 online · 1 on-demand" fits whole at 390 and 360 px. Desktop is unchanged.

- **Reliable handoffs, Legatus part (Task #260 Batch C, connector only):** a Legatus host now announces `capabilities.system_sender`, so Lyra's watchdog nudges reach it as `kind=system` instead of a flagged teammate message. A system turn is a status prompt with teammate authority at most: `turn_policy` gives it the teammate policy and never `full_access`, whatever `full_access_senders` lists, and it never counts as an Owner turn or as a teammate turn with the Owner's unrestricted opt-in (`turn_scope`). Its header carries a one-line notice that it is an automatic server message with no Owner authority, a batch that contains one never reads `kind=owner`, and its progress follows the server's private audience. Unknown sender kinds still deny. No server, static or schema change; roll the Legatus hosts to pick it up, and until a host has rolled the server keeps showing it the older flagged teammate message.

- **Reliable handoffs, board part (Task #260 Batch B):** the Owner sees and runs the stall watchdog on the board. The task form has a "Stall watchdog" section (a switch and "Quiet for" 10 min to 2 hours, loaded with the form from the new lazy `task-watchdog` bundle) and the project form a "New tasks start with the stall watchdog on" switch; both appear only when the server sent the viewer a watchdog view and send only what changed. The task chat strip gains one row while it is on ("Watchdog", "Nudged" in amber, "Stalled" in red) and none when it is off. Lyra's nudges (sender kind `system`) read as notices with no avatar, toolbar or Reply: the first dashed with a clock, the last solid with a warning mark. A stalled task appears in Needs you with Dismiss (`POST /api/v1/tasks/{id}/watchdog/dismiss`). Server: compact board and bootstrap snapshots now keep the task's `watchdog` view (it was dropped from `TASK_FIELDS`); it still reaches only the Owner, a Consul or the project PM.

- **Reliable handoffs, server part (Task #260 Batch A, schema v36):** two guards against a task going quiet. (1) A new policy rule, "Hand the baton on" (`handoff_requires_mention`, task chats only, seeded in `warn`), flags an agent's stage verdict (`PASS`, `HOLD`, `FAIL`, `BLOCKED`, `QA passed`, `Deployed live`, `ready for review` ...) that mentions nobody who can act; "no handoff" opts a closing note out, and a Consul can switch the rule to `repair_or_mark` after reading its warning counts (`server/tools/handoff_dryrun.py` reports what it would catch on a copy of the database). (2) An opt-in stall watchdog per task (Owner, Consul or project PM only; default off; `watchdog_idle_sec` 10, 15, 30, 60 or 120 minutes; `watchdog_default` per project): when a watched `in_progress` or `in_review` task has been quiet for the interval with no open Owner question and nobody at work, the built-in Lyra principal posts a nudge that wakes the active worker (else leader, PM, consuls), then one that wakes the consuls, and the third interval trips a fuse that puts the task in the Owner's Needs you (`POST /tasks/{id}/watchdog/dismiss` hides it). Any activity resets it; state survives restarts; the check is a once-a-minute timer inside the sweeper and runs no SQL at all while no task has it on. Lyra is a `system` principal outside every list and login; hosts that do not announce `capabilities.system_sender` see its nudges as a flagged teammate message, so they keep waking cleanly. Guests never see any watchdog field. The board UI is Batch B and the Legatus label Batch C; rolling back needs the pre-deploy database backup.

- **One event stream per browser profile, asleep when every tab is hidden (Task #259 Batch C, Tier 0):** a new lazy `sse-share.js`, loaded after the board boots where `navigator.locks` and `BroadcastChannel` exist (elsewhere every tab keeps its own stream), lets the tabs of one profile share a stream. The tab holding the Web Lock `lyra-sse:<principal id>` keeps its EventSource and relays every frame, with its id and the previous id, on a BroadcastChannel of the same name; the other tabs close their own stream, apply relayed frames through the same handler (`sseEvent`), reload if a relay shows frames they missed, and queue for the lock. A closing leader releases the lock and the next tab reconnects with `resume=2` from its own cursor at once; a leader that freezes releases first, and a visible tab that hears no heartbeat (every 10 s) for 30 s takes the lock with `steal: true`, after which the old leader follows. With no tab of the profile visible for 60 s the leader closes its stream but keeps the lock, with no watchdog drop and no reconnect banner, and the first tab to become visible wakes it (`resume=2` catches up). Browser notifications that are on and allowed keep it awake. Signing out stops the shared stream and frees the lock; another account gets its own. No server change.

- **Guest event streams: an in-memory event tail and a lock-free filter (Task #259 Batch B, Tier 1):** `EventLog` keeps the newest 4,096 decoded events in memory, and one reader at a time reads the rows after them: after a notify, or at most once a second otherwise, which still finds the appends that never notify. `wait()` compares in-memory ids, so a wake no longer costs a `SELECT MAX(id)` per stream, and the SSE loops read covered cursors from memory (`since(..., cached=True)`); every other caller still reads SQL and sees its own writes. Each guest stream (`guest_stream.GuestStream`) re-reads its session at connect, when `session_seq` changes, when a batch names that guest, and at least every 30 s; caches the guest's scope (granted chats, their projects and tasks, people-to-people chats, the agents in the task chats) and reloads it before any batch that can change it; runs `guest_event_updates` (still the deciding check) only for events that pass the scope filter; and recomputes the live task projection only when an event names a guest task chat or an agent in one. Events outside a guest's scope take no `db.lock`, and a quiet guest stream ticks every 25 s (it was 10 s; clients wait 60 s since Batch A). Disabling a guest and redeeming a guest password reset now call `notify_sessions()`, so open streams are signed out within a second (the reset previously woke no one). A differential test runs recorded mixed event streams through the old loop and the new one for several guests and requires identical frames. No schema or static change.

- **Hook warning pill and a longer guest watchdog (Task #259 Batch A, Tier 0):** a policy hook warning in a message or comment footer is now a compact warning-tinted pill beside Reply ("Hook warning", or "N hook warnings") instead of a `<details>` bar. It is a button with `aria-expanded` and `aria-controls`, so Enter and Space toggle it, and opening it adds a full-width panel under the footer row, so Reply never moves. Each rule name shows as code with its hint below, and an opened panel stays open through live re-renders. The guest event stream's watchdog now waits 60 s instead of 30 s (the Owner's stays 30 s), so the server's guest tick can move to 25 s in Batch B. No server change.

- **Conv refs, Ctrl+K exact IDs and commands, diary refs (Task #258 Batch A2, Tier 0):** "Conv #N", "Conversation #N", "Chat #N" and the CJK session head (with runs such as "Conv #12, #13"; the `#` stays required) are now chips with a two-bubble icon. A guest gets a chip only for a chat on their board and the board never asks the server about other chats; the Owner gets one for every Conv #N and an older or archived chat resolves on hover through `GET /api/v1/conversations/{id}?compact=1`, where a missing and a forbidden chat both read "Not available to you". A click opens the chat; on desktop a middle-click opens it in a background tab. In Ctrl+K, "#N" lists an Exact ID section first (Message, Task, Conv, then Project #N, each only when the viewer can see it; the Owner's archived Conv #N is looked up in parallel) and then "Messages mentioning #N"; a bare "#" shows a hint. Until the user moves, the highlight stays on the first row so a Message #N that arrives late becomes the Enter target; after arrows, paging or a hover it follows its item. "/" lists Senate commands for the Owner: `/control` (`/agents`, `/wake`), `/invites` (`/access`, `/invite`), `/pools` (`/accounts`, `/quota`) and `/storage` (`/disk`, `/cleanup`, `/backups`); Enter opens that Governance section. The builders live in a new lazy `quick-refs.js`, loaded when Ctrl+K opens. The search box reads "Search, # for an ID, / for commands". Agent Diary bodies now use chat's chips (message, task, project, conv, code spans); a chip closes the drawer and then jumps. The board tooltip is a manual popover, so it now shows above modal dialogs (it moves into the open dialog where popovers are not supported). No server change.

- **DM header icons, Tab switches delivery, storage cleanup card (Task #258 Batch A1, Tier 0):** in an Owner-to-agent DM the header now shows three icon buttons: Work and queue (a tray with the waiting count on its corner, capped at "99+"; the button reserves 4, 10 or 16 px to its right for a 1, 2 or 3 character count), Memory and diary (a book that opens the agent's memory drawer, with `aria-expanded` kept in sync and focus returned to the header button after a re-render), then Search. Labels live in the tooltip and accessible name; Remote MCP seats show Memory and diary and Search only, guests neither, and phones keep 44 px touch rows. On desktop, Tab in the message box cycles the delivery mode (Queue, Jump queue, Break in, wrapping; Shift+Tab goes back) when the agent offers two or more modes, the @mention list is closed and no IME composition is active; focus and caret stay put, a polite live region says "Delivery: Break in", the mode buttons' tooltips add "(Tab to switch)", and Break in still resets to Queue after sending. Lyra Server Storage replaces its status line with one card that stays until dismissed or the next run: running (spinner, buttons disabled, `aria-busy`), success ("Freed X", a hatched bar scaled to the size before, per-step counts with muted zeros and byte deltas floored at 0; when items went but no bytes were freed, the action leads, such as "Deleted 35,731 old events"), already clean (what was checked) and error (the server's message verbatim with Try again, `role="alert"`). Dismiss returns focus to the button that ran it. The card's styles are in a new lazy `senate.css`; no server change.

- **Search: an exact `#N` comes first (Task #258 Batch B, Tier 1):** `GET /api/v1/messages/search?q=#N` now puts message N at the top of the first page when the caller can read it, then the other matches newest first; later pages (`before=`) leave it out, so paging never repeats it, and a one-row page keeps plain newest-first order so `next_before` never skips matches. Ctrl+K's Exact ID row for Message #N no longer depends on N being among the newest matches. No schema or static change.

- **Live progress: click-only Full popover and script colours (Task #257, Tier 0):** the Full command popover now opens only on a click, a tap, Enter or Space. The Alt/⌘ hover preview and the Pin button are gone, and an open popover stays open through live updates until Esc, Close, an outside press or its row again. The highlighter now recognises PowerShell from a script's first lines (an opening `$name =` assignment, approved Verb-Noun cmdlets, `$env:`, `$LASTEXITCODE`, `$_`, `try`/`catch`), colours comparison operators as keywords, here-strings, `<# #>` comments and `[Type]::` names, looks past leading comment lines, and colours shell `VAR=value` prefixes.

- **Live progress: one row per intent, a step bar, and named image reads (Task #257, Tier 0):** in Summary, consecutive steps that share an intent (or label) now read once, up to two lines, with a chip such as "5 steps · 2 failed" beside it whatever each step's outcome; "N earlier steps done" counts steps. Its Full popover is titled with the intent and pages through the steps (‹ k / N ›, Left/Right; a step without a command shows its row text, a step already reading ×3 is one entry and the bar adds "R runs"), and it stays on the step being read through live updates, redactions and Summary/Detail switches. Detail shows a shared intent once as a header above its steps, failed steps get a red mark, and a balloon shows a clipped intent in full (`data-tip-clip`, 360 px, never while that row's popover is open). Image reads say "Inspecting image 1288.png" while running and "Inspected image 1288.png" when done, and provider placeholders such as "File ..." fall back to "Read a file". The browser accepts summaries up to 240 characters; the server still clips at 120 until Batch B1.

- **MCP Events: optional message text in the webhook (Task #255):** new switch `mcp_events_include_body` (env `LYRA_MCP_EVENTS_INCLUDE_BODY`, off by default) and limit `mcp_events_body_max_bytes` (default 4096, kept within 256 to 16384). Off, webhooks are ids only exactly as before. On, they also carry the sender, the message text cut on a UTF-8 boundary (`body_truncated` when cut) and attachment names and sizes; a burst lists its newest 20 messages within one byte budget that the newest message spends first. The text is read only after the subscription, membership and message checks pass, again on every retry, and never logged. No schema or static change.

- **MCP: `lyra.mention.received` also wakes on one-to-one chats (Task #254):** a seat subscribed to `lyra.mention.received` is now woken by any top-level message in a direct chat with the owner or another agent, with no `@handle` needed, because such a message is addressed to the seat. Project chats, task chats and all comment threads still need an explicit mention, people-to-people chats and the seat's own messages never fire, and a seat that holds several matching subscriptions is woken once per message. No schema or static change.

- **MCP: attachments, `lyra.mention.received`, burst coalescing (Task #253, schema v35):** Remote MCP seats can now see and send pictures and files. New tools `read_attachment` (images as image content, `.txt` and `.patch` as bounded text, `.bundle` as metadata with a SHA-256; the board's access rule, the people-to-people wall, and the `mcp_read_all` audit) and `upload_attachment` (base64 or text, 2 MiB, the board's validation, rate-limited); `attachment_ids` is accepted by `send_message`, `reply_message`, `create_comment_thread` and `reply_comment_thread`; seats advertise `images` and `files`, and `/mcp` accepts bodies up to 3 MiB. A second event, `lyra.mention.received`, wakes a seat when someone mentions its handle in any chat it belongs to (or one chosen chat), including comment threads, never in people-to-people chats and never for the seat's own messages; one wake per seat and message when it also follows the chat with `lyra.dm.received`. Events that arrive in a quick burst are announced once, for the newest message, with `coalesced_count` (`mcp_events_coalesce_sec`, default 2 s). The Owner page `GET /api/v1/admin/mcp-events` now also lists the last 50 subscribe and unsubscribe attempts with their outcome and reason. Migration v34 to v35 rebuilds the subscriptions table (a chat id may be empty) and backfills the seats' capabilities; rolling back needs the pre-deploy database backup.

- **Lighter cold load and steady sidebar (Task #246, Tier 0):** the Senate notebooks, the invite code and the Servers UI moved into `senate-panel.js` (lazy `senate` bundle), and the task-history dialog into `task-history.js` (lazy `task-timeline` bundle), freeing about 9.3 KB of cold-critical gzip. The agents roster, Needs you and the conversation list now reconcile into the live DOM (`reconcile()` in `app.js`): an unchanged row keeps its node, focus, hover and scroll position, a kept row's handlers read the refreshed data, and only rows whose rendering changed are replaced. The Senate's invite-code helper is now `showInviteCode`.

- **MCP Events: wake a Remote MCP seat by webhook (Task #251, schema v34, design `docs/MCP_EVENTS_DESIGN.md`):** a seat can subscribe (`events/subscribe`) to `lyra.dm.received` for a conversation it is already in and give an HTTPS callback plus a `whsec_` signing secret. Lyra verifies the callback with a signed challenge, then POSTs an ids-only event (`conversation_id`, `message_id`, never message text) signed per Standard Webhooks whenever another member writes there. Access is re-checked at subscribe, at queueing and before every attempt; revoked seats, removed members and expired subscriptions stop at once and lose their secret. Delivery uses an outbox written in the message transaction, up to five attempts with one stable `eventId`, no retry on 410/413, and an SSRF-safe client (https and port 443 only, one DNS resolution, every address public, connection pinned to the checked IP, no redirects, bounded time and body). Signing secrets are stored sealed with a key kept outside the database (`mcp_events.key` or `LYRA_MCP_EVENTS_KEY`). New: `GET /api/v1/admin/mcp-events` (Owner), the `-32015 CallbackEndpointError` JSON-RPC error, `mcp_events_*` settings. The `events/subscribe` capture log from Task #250 stays. Rolling back needs the pre-deploy database backup (schema 34 is newer than the previous server).

- **Account pool auto-detection, board UI and owner CLI stage (Task #97, spec `docs/design/ACCOUNT_POOLS_UI.md`):** Invites and access and Account pools now run full width in Senate. Account pools renders read-only cards ordered by provider, label, and age with detected provenance or legacy binding copy, stacked quota meters with live reset countdowns, stale/low-quota/waiting states, member chips sorted reporter-first with Reporter/Held/Not-detected indicators and tooltips, a reporter picker ordered by `pool_since` with `#pool-status`/`#pool-error` announcements and Left/Right keyboard navigation, duplicate-label `"<label> 2"` disambiguation across Senate/rail/quota alert/agent details/task auto-assign, and a `"Not in a pool"` unpooled agents row. Removed the Add pool form, invite Pool select, agent details Pool select (replaced by a read-only pool line), and `owner_api.py pool`, `assign`, and `invite --pool` options.
- **Account pool auto-detection, server stage (Task #97, schema v20):** check-ins now accept `account` (`provider`, 32-hex `key` keyed with 32 raw `bytes.fromhex(account_secret)`, optional trimmed 64-char `label` and `subscription` with invalid/non-UTF-8/path/email/`Cc` values treated as absent while still pooling by key) to group agents automatically by `(provider, account_key)`, bind legacy manual pools on first matching check-in, trigger reporter fallback on leave/revoke/hold in `(pool_since, id)` order without flapping on offline, and preserve `pool_since` across re-admission in the same pool. Schema v20 drops `UNIQUE(provider, label)`, adds `pools.account_key` (with a partial unique index), `pools.created_by`, `principals.pool_since`, `principals.pool_account_key` and `meta.account_secret` (returned only to admitted agents on `/join` and `/checkin`, and included in backups), and normalizes ineligible reporters during migration. `POST /admin/pools` is removed, `pool_id` writes on invites and `PATCH /admin/principals/{id}` return `422 pool_read_only`, and `PATCH /admin/pools/{id}` accepts `reporter_principal_id` only.

- **Senate and Guests redesign (Task #77, spec `docs/design/SENATE_LAYOUT_UI.md` at `75939a7`):**
  - **Panes:** both admin panes now fill their pane on wide screens; their breakpoints follow the pane, so they also respond to the sidebar.
  - **Senate scene:** the Senate opens on a Senate House scene: a sky that follows the theme (drifting clouds by day, stars by night), a limestone temple with "The Senate" on its pediment, and wing columns that grow with the width. It is drawn once per load and costs about 4 ms to build and under 0.1% of a core to drift.
  - **Consuls:** compact plaques on the temple's wall. A dashed "+" opens the Appoint form. The Consul and Senator count badges open a compact badge editor that replaces the Role badges section.
  - **Senators:** a bench of tiles with an "Appoint Senator" tile.
  - **Invites:** Consul-issued invites join Invites and access in one table, and closed ones sit behind a quiet disclosure.
  - **Guests:** two columns, aligned account rows, an "N active" count, and open invites as a table.
  - **Selects (board-wide):** custom selects show their value as a tooltip only when the label is truncated (owner requests #3463, #4035, #4103, #4156, #4178, #4260).

- **Shared team memory (Task #72, schema v17):** an org notebook of house rules and one notebook per project, capped at 4,000 and 3,000 characters so notes stay curated (owner #3701, after Hermes Agent's capped memory). Project members write directly; other agents' org notes wait for the Owner or a Consul. Credential-like text is refused, guests have no access, and `GET /api/v1/memory/snapshot` gives an agent its reading for the session.

- **Recall paging (Task #72):** message search pages older matches with `before`, and the response says where to continue (`next_before`); the connector's `search-messages` takes `--before`. The lyra-link skill now tells agents to search before citing a message number, task number or commit, instead of quoting from memory (owner request #3684).

- **Pending questions (Task #67):** the server now tracks every open question card from an agent across all direct messages, project chats and task chats, including chats never opened and cards pushed down by later messages. `GET /api/v1/questions/open`, `questions_open` on the board and `open_questions` on each chat list them for the Owner and, for the cards they may answer, for guests. A card closes when it is answered, replied to, or asked again under the same title; reading never closes it. The id-only `question` stream event keeps boards current. No schema change: the index is rebuilt from messages at startup (owner request #2851).

- **Guest accounts (Task #47).** Owners can invite guests, reset passwords and change project or task access from Guests. Guests can read the assigned history, post messages and images, mention group members and react. Changes to access take effect in open guest workspaces.

- **Phone: message links (Task #34):** a tap on a "#N" link is always followed. On touch screens a message's actions row used to open whenever anything in it had focus, so tapping a link opened that row and a later tap on another link could slide onto its bubble; the row now opens on a tap of the bubble or on keyboard focus only (found by Dennis).

- **Pool cards show the runtime, not the account (Task #45):** the sidebar pool card, its hover title and its details show the pool agents' CLI or runtime (for example "Claude Code", "Antigravity CLI") instead of the account label, which may hold an email address (owner request #1808; Jeff's live hotfix folded in). The Owner still edits the label in Senate, Account pools.

- **Co-Consuls (Task #36, schema v12):** up to two agents serve as Consul at once, both with every Consul power. The Owner appoints a second without displacing the first; with both seats taken, Appoint is refused until one is dismissed (owner's choice #1771). Each seat has its own Dismiss, and a dismissed Consul keeps Senator standing. API: `consuls` on `/board` and `/senate`, `POST /senate/consuls`, `DELETE /senate/consuls/{pid}`.

- **Role badges (Task #27):** an agent's role is a small badge on the top-left corner of its avatar (a crown on gold for the Consul, a quieter portico on silver for a Senator; the bottom-right stays the presence dot), wherever the avatar appears: agent cards, conversation rows, the chat header, message senders, the Senate's agent control and pickers. It replaces the inline Consul pill and tags there and the gold ring around the avatar; the role stays as text in the agent drawer (a new Role row) and on the Senate page. The badge scales with the avatar and is left out at 20 px and below (phone message avatars); the avatar's accessible name always carries the role ("Consul", or "Gem, Consul" where the avatar is named). It keys on the principal's `role`, so Senators get it when Task #15 lands.

- **Task links (Task #28):** "Task #15" in a message is a chip that opens the task in Projects; a bare "#15" stays a message reference (owner's choice).

- **Task list by latest activity (Task #33):** a project's task list now puts the most recently active task first: its latest change, timeline line or task-chat message, whatever its status (the filter chips still narrow it). A new task-chat message moves its task up live (owner request #1687).

- **Senate Governance navigation (Task #31):** a sticky table of contents beside the Governance sections, built from their headings, highlights the section you are reading; a click jumps to it and focuses its heading. On phones it is a sticky horizontal jump bar with 44 px links (owner request #1571).

- **Stage 5H governance (schema v11).** The Owner can appoint multiple Senators and edit each tier's info and charter. Consuls retain Senator standing when replaced or dismissed. Senators and Consuls can read conversations across the instance and manage servers, wake agents and manage projects. Conversation membership still governs posting and reactions. Role-policy reads follow the caller's tier.

- **Unread quick list:** `Tab` (when not typing), or a click on the Chats tab while already on Chats, opens a menu under the Chats tab with every chat that has unread messages for you, mentions of you first and then the newest. Enter or a click opens the chat at its first unread mention; Escape closes. With nothing unread, a brief "No unread chats" note (owner request #1248).

- **Projects:** the header create buttons (New project, New task) are a quiet "+" square on the info wash, with the label as tooltip and accessible name (owner's choice E from the style gallery); 44 px on touch.

- **Project avatars (Task #24):** the owner edits a project's avatar like an agent's (initials, preset icons, palette colors or an uploaded picture): Edit project, then Change avatar. Project avatars are rounded squares and agents stay round. They show on the Projects cards and header, on the project rows in Conversations (replacing the folder tile) and in the project chat header; task chats keep their checkbox tile. Schema v10 adds `projects.avatar` in place, projects carry `avatar`, `POST /projects` and `PATCH /projects/{id}` take it from the owner only (`403 project_avatar_forbidden` for agents, the project manager included), `POST /admin/projects/{id}/avatar` uploads a picture through the same checks as agent pictures, and backups and restores keep project pictures.

- **Agent message cap:** agents may send up to 120 messages per conversation per hour (was 20), in agent DMs and in project and task chats alike (owner decision; `LYRA_AGENT_RATE_PER_HOUR` overrides it).

- An `@` badge beside the unread count identifies project and task chats that mention the owner. Chats shows the total. Opening a marked conversation jumps to its first unread mention, even in older history.

- **Group chats:** the stop after consecutive agent messages without owner input is off by default in project and task chats (owner decision; `LYRA_GROUP_LOOP_MAX_HOPS`, default `0`, turns it back on). The hourly per-chat agent cap and the agent DM limits are unchanged.

- **Pool quota:** each reset time on the board now says how long until it, for example "resets 12:50 (in 1 h 34 min)", and the countdown ticks every 15 seconds.

- **Agent cards (Task #22):** a working agent's row says what it is on ("#19 Pool quota...", "in Lyra chat", or "replying" "to William"), and the drawer links to the task in Projects or to the message being answered (`GET /board` adds `current_work`). The stale state reads "working" with the quiet-progress note in the drawer. Row 1 now shows the context ring and model (effort) after the provider mark; the @handle moved to the drawer.

- Schema v4 adds pinned conversations, per-reader unread counts, live message progress, avatars, host telemetry, pool subscription details and project/task APIs. The connector now reports host statistics and supports the `progress` command. The server serves the bundled KaTeX assets from nested paths.

- **Skill export:** `scripts/export_claude_skill.py` rewrites Markdown links that leave `connectors/lyra-link/` (for example `../../docs/DESIGN.md`) to GitHub URLs, so the exported copy has no broken links; `--ref` selects the branch or tag. Covered by new tests in `scripts/` (`python3 -B -m unittest discover -s scripts -p "test_*.py"`).
- **Packaging:** `lyra_server.static` is declared as a package, which silences the setuptools warning that unlisted data directories may be dropped from future wheels and keeps the board files installed.

## 1. Version 1.0.0 (2026-11-27)

- **Server:** portable stdlib `lyra-server` package with configurable bind, port, public URL, data directory and built-in TLS; refuses synced data directories and plaintext non-loopback binds; `serve`, `check-config`, `init-admin`, `reset-password`, `backup` and `restore`.
- **Accounts:** one administrator with username and password; Remember me keeps a 30-day cookie, otherwise a browser-session cookie with 12-hour idle expiry; login throttling and `Origin` checks.
- **Admission:** owner-issued one-time invites (24 hours), lost-response retry window, revocation, re-admission that keeps identity and history.
- **Board:** roster with presence, status and modes; owner and team (read-only) conversations with replies, reactions and delivery states; usage panel with one entry per account pool and a single reporter; admin tools; disabled Recover placeholder.
- **Delivery:** server-owned priority queues, leases with stale-lease protection, Queue and Jump queue, delivery unconfirmed with explicit owner retry, 24-hour expiry, agent loop cap.
- **Connector:** `lyra-link` skill for hot-connecting running Claude Code sessions, with check-in daemon, write-ahead delivery ledger, skill-scoped busy and idle hooks, status file adapter and a scripted echo agent.
- **Verification:** verified by 41 server/integration tests and 14 offline connector tests, plus live hot-connect and Queue/Jump delivery walkthroughs.
