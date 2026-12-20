# MCP Events design (Task #251, extended by Task #253)

## 1. Purpose

A Remote MCP seat (for example a ChatGPT agent) can only act while someone is talking to it. MCP Events lets such a
seat subscribe to `lyra.dm.received` for one conversation it already belongs to. Lyra then POSTs a small signed webhook
whenever another member writes there, and the platform behind the seat can wake it up. This follows the MCP Events
draft as ChatGPT implements it: webhook delivery, signed verification challenge, Standard Webhooks signatures.
Polling, streaming and replay are not offered.

## 2. Files

- `server/lyra_server/egress.py`: callback URL rules, address policy, pinned HTTPS client, `whsec_` parsing and
  Standard Webhooks signing. No database access.
- `server/lyra_server/mcp_events.py`: `McpEventsMixin` (subscribe, unsubscribe, list, outbox, workers, sweep, owner
  view) and `SecretBox`. Mixed into `Lyra` in `core.py`.
- `server/lyra_server/mcp.py`: advertises `events` in `initialize`, keeps the redacted capture log
  (`/api/v1/admin/mcp-events-probe`) in front of the real handlers, and defines the event.
- `server/lyra_server/messaging.py`: two call sites of `_mcp_events_enqueue`, inside the message transaction.
- Schema v34 (`schema.sql`, marker `-- MCP Events v34`): `mcp_event_subscriptions`, `mcp_event_outbox`. Schema v35 (Task #253)
  reshapes them: `conversation_id` is nullable (all chats), the outbox gains `comment_thread_id` and `coalesced_into`, and
  `db.py:_migrate_v35` first gives existing MCP seats image and file capabilities (its own, idempotent transaction, so a
  failure is retried at the next start), then rebuilds a v34 table with SQLite's create, copy, drop, rename recipe and bumps
  the version in one transaction (foreign keys off during the rebuild, a warning if `foreign_key_check` finds rows).

## 3. Protocol

- `events/list` returns two events. `lyra.dm.received`: input `{conversation_id}` (required), fires for every message another
  member writes in that chat. `lyra.mention.received` (Task #253): input `{}` (every chat the seat belongs to) or
  `{conversation_id}`, fires when the message mentions the seat's `@handle` (top-level or in a comment thread) and, since
  Task #254, on any top-level message in a one-to-one chat with the owner or another agent. Payload
  ids only: `{conversation_id, message_id}`, plus `comment_thread_id` for a mention inside a comment thread and
  `coalesced_count` for a burst. Message text and attachments never leave Lyra, unless the Owner turns on `mcp_events_include_body` (section 10a).
- `events/subscribe` params: `name`, `arguments`, `delivery {mode: "webhook", url, secret}`, optional `cursor`, optional
  `ttlMs` (top level or inside `delivery`). Result `{id, refreshBefore, cursor: null, truncated}`.
  - `id` is deterministic: `sub_` plus a SHA-256 prefix of principal id, event name, canonical arguments and the
    canonical callback URL. Subscribing again with the same identity refreshes the same subscription.
  - `refreshBefore` is the granted expiry. Default 24 h, minimum 5 min, maximum 7 days. `ttlMs: null` (no expiry) is
    never granted. ChatGPT refreshes before it.
  - A non-null `cursor` yields `truncated: true`: nothing is replayable.
- Verification: before accepting, Lyra POSTs `{"type":"verification","challenge":"<random>"}` signed with the new
  secret (`webhook-id: msg_verification_*`, `webhook-timestamp`, `webhook-signature`, `X-MCP-Subscription-Id`) and
  requires a 2xx that echoes the challenge. Failures return JSON-RPC `-32015 CallbackEndpointError` with
  `data.reason` in `challenge_failed`, `redirect_not_followed`, `timeout`, `tls_error`, `unreachable`, `dns_failed`,
  `blocked_address`, `busy`. A refresh with the same secret within 10 minutes of the last real challenge is not
  re-verified. The cache never extends itself: `verified_at` only moves when a challenge actually succeeded, and the
  cached proof is checked again inside the writing transaction (if it changed or aged out meanwhile, the subscribe is
  redone with a real challenge).
- `events/unsubscribe` deletes the matching subscription (and its sealed secret) and always returns `{}`.
- Delivery: `POST` of `{"eventId","name","timestamp","data","cursor":null}`, `webhook-id` equal to `eventId`,
  `webhook-signature` = `v1,base64(HMAC-SHA256(key, "<id>.<timestamp>.<body>"))`. During the 5 minutes after a secret
  rotation both signatures are sent, space separated.

## 4. Access rules (checked at subscribe, at enqueue, and again before every attempt)

- The seat must be an admitted agent and a member of the conversation (`_can_chat`, the rule `read_conversation` uses).
  Chats the seat is not in answer with the same error as chats that do not exist.
- The seat's own messages and comment-thread messages never produce events.
- Seat revoked, membership removed or subscription expired: delivery stops, pending events are dropped and the secret is
  erased (`inactive_reason` records why). A later subscribe from the seat reactivates it.
- Limits: 25 live subscriptions per seat, 500 in total, 30 subscribe calls per seat per 10 minutes. The two counts are
  checked once early (to refuse before any network call) and again inside the writing transaction, which makes the
  limit atomic with the insert.
- Secret rotation: a changed secret is signed with both keys for 5 minutes (`webhook-signature` lists both). A refresh
  with an unchanged key keeps that window; the sweep erases the old key when it ends.
- Malformed client values (huge `ttlMs`, odd verification echoes, deeply nested JSON) are JSON-RPC errors; an unexpected
  server error inside an events method is `-32603`, never an HTTP 500.

## 5. Storage and secrets

- The signing secret is stored sealed (`secret_box`, format `v1.<nonce>.<ciphertext>.<tag>`): HMAC-SHA256 keystream plus
  HMAC-SHA256 tag (encrypt-then-MAC), separate derived keys, fresh 16-byte nonce, tag bound to the subscription id.
  The standard library has no AEAD cipher and Lyra has no third-party dependencies, so this is the plain construction.
- The master key is 32 random bytes in `<data dir>/mcp_events.key` (mode 0600, created on first use) or hex in
  `LYRA_MCP_EVENTS_KEY`. It is deliberately not in the database, so a database backup alone cannot open the secrets.
  A restore without the key file makes every secret unreadable: subscriptions switch themselves off (`secret_unreadable`)
  and the seat's next refresh recreates them. Copy the key file with the database to keep subscriptions alive.
- Secrets, callback paths and queries are never logged and never shown on the Owner page.

## 6. Outbox and workers

- Outbox rows (`pending`, `delivered`, `failed`, `dropped`) are inserted in the same transaction as the message, inside a
  savepoint: a queueing failure never blocks a message. One row per (subscription, message). Cap 200 pending per
  subscription (oldest dropped). Events older than 24 h are dropped.
- Worker threads (`mcp_events_workers`, default 2) claim rows with a 45 s lease and a per-claim token, re-check
  access, sign and send. No network call is made while the database lock is held.
- Stale results are fenced. A row's outcome is recorded only by the holder of its lease token, and that check comes
  first: a worker that lost its lease changes nothing else. A subscription's `generation` is a number from one
  server-wide counter (`meta.mcp_events_rev`) and every accepted change takes a fresh one: creation, every refresh
  (even with an unchanged key), a secret change, a switch-off and a return after one. Numbers never repeat, not even
  across unsubscribe and recreate, so an attempt that started before any of those changes can never match afterwards: a
  late 410 or a late failure cannot disable a subscription that was renewed or recreated meanwhile. Expiry and
  switch-off drop everything still queued in the same transaction, and a renewal after either starts with an empty queue.
- Attempts: up to 5 per event with waits of 10 s, 1 min, 5 min and 30 min. The `eventId` never changes; the timestamp and
  signature are fresh per attempt.
- Never retried: `410` (the subscription is switched off), `413`, other 3xx/4xx. `408`, `425`, `429`, 5xx and transport
  errors are retried. Five consecutive failed events switch the subscription off (`callback_failing`).
- An outbox row is not an at-most-once guarantee: a crash after a 2xx but before the update repeats the event with the
  same `eventId`. Receivers must treat `eventId` as an idempotency key (the protocol says events can also arrive out of
  order).

## 7. SSRF policy (egress.py)

- URL: `https` only, a public DNS name (at least two labels, a letter-led last label, no `localhost`, `.local`,
  `.internal` and similar), port 443 only, printable ASCII, no credentials, no fragment, at most 2048 characters.
- Address: the name is resolved once, in a helper thread the deadline can abandon. At most 8 such lookups exist
  process-wide: a permit is taken before a helper starts and returned only when that helper ends, so a stalled resolver
  makes further calls fail fast (`resolver_busy`, retried like a timeout) instead of piling up threads. Every answer must be public, and a
  single bad answer refuses the whole host. IPv4: the special-purpose blocks are listed in `egress.py` (private, CGNAT,
  loopback, link-local including the cloud metadata address, documentation, benchmarking, multicast, reserved).
  IPv6: only `2000::/3` is allowed, minus the special-purpose blocks inside it (IETF protocol space with Teredo and
  ORCHID, documentation, 6to4, direct-delegation AS112, segment-routing SIDs); everything outside it (loopback,
  NAT64, unique-local, link-local, multicast, ...) fails that rule alone. IPv4-mapped IPv6 is judged as IPv4. These are
  our own tables, not the runtime's `is_global`, which differs between Python versions.
- Connection: the client dials the validated IPs (up to four, in resolver order, falling through to the next one if a
  connect fails), while TLS SNI, certificate verification (default trust store, TLS 1.2
  or newer) and the `Host` header use the original name. Redirects are not followed. The client speaks HTTP/1.1 itself
  (one request, `Connection: close`, Content-Length, chunked or read-to-close responses) so that a single monotonic
  15 s deadline covers name resolution, connect, TLS, send and every read: each blocking call gets only the time
  that is left, and nothing is cancelled from another thread. The response body is capped at 4 KiB (verification) or
  1 KiB (events). The same rules apply to the verification request and to every delivery.

## 8. Operations

- Owner-only status: `GET /api/v1/admin/mcp-events` (subscriptions with host class, state, last success or failure;
  outbox counts; the 20 most recent events). The redacted capture log stays at `/api/v1/admin/mcp-events-probe`.
- Settings (all `LYRA_*` env or TOML): `mcp_events_default_ttl_sec`, `mcp_events_min_ttl_sec`, `mcp_events_max_ttl_sec`,
  `mcp_events_max_per_seat`, `mcp_events_max_total`, `mcp_events_max_attempts`, `mcp_events_workers` (0 turns delivery
  off), `mcp_events_pending_cap`, `mcp_events_event_ttl_sec`, `mcp_events_max_failed_events`,
  `mcp_events_verify_cache_sec`, `mcp_events_subscribe_max_per_window`, `mcp_events_key`, `mcp_events_coalesce_sec`,
  `mcp_upload_max_bytes`, `mcp_inline_attachment_bytes`, `mcp_max_body_bytes`, `mcp_upload_max_per_window`,
  `mcp_events_include_body`, `mcp_events_body_max_bytes`.
- Rollback from schema 35 to 34 (or 34 to 33): restore the pre-deploy database backup. The two new tables are additive, and an older
  server that opens a v34 database refuses to start (`database schema 34 is newer`), so a code-only rollback needs the
  backup too. Nothing else in the schema changed.

## 9. lyra.mention.received (Task #253)

- A message fires it when its body mentions the seat's handle (outside code spans, the same parser as the board). Any
  sender who may post in the chat counts. In a top-level one-to-one chat (`owner_agent` or `agent_agent`) no @handle is
  needed: every message from the other side is addressed to the seat, so it fires there too (Task #254). Project chats, task
  chats and every comment thread, including one inside a DM, still need an explicit mention. It never fires for a people-to-people chat, for the seat's own messages, or for a
  chat the seat is not in: membership is checked at subscribe (when a chat is named), at queueing and before every attempt,
  and `mcp_read_all` never widens it. Losing one chat drops that wake only: an all-chats subscription stays on, a
  chat-bound one switches off as before.
- One wake per seat and message. When the seat also holds a `lyra.dm.received` subscription for that chat, the DM subscription
  carries the wake and the mention one stays quiet; two mention subscriptions with the same callback also wake once. In a
  one-to-one chat a seat wakes once however many of its subscriptions match, even with different callbacks.
- Subscription identity includes the event name and canonical arguments, so `{}` and `{conversation_id: X}` are two
  subscriptions. `arguments` may be left out for `{}`. Limits, verification, signing, retries and fencing are the same.

## 10. Bursts and the attempt log (Task #253)

- Coalescing (`mcp_events_coalesce_sec`, default 2 s, 0 turns it off): a new event is due after that debounce window. When a
  worker claims a fresh row it attaches every other fresh pending row of the same burst (same subscription, chat and comment
  thread, `coalesced_into`), and one webhook announces the newest message with `coalesced_count`. The head row's `eventId`
  and lease carry the delivery; riders end with it (`dropped` as `coalesced` on success, `failed` or `dropped` with it
  otherwise) and wait attached while it retries. A row that is already retrying never absorbs or is absorbed.
  A burst is only what arrived within the window after its first message (`created_at`), however late the worker gets to
  it, so messages a minute apart never merge. Riders whose head is evicted or expires are released back to ordinary rows
  in the same transaction (and again at every claim), so nothing stays attached to a delivery that will not happen.
- An announcement keeps its `eventId` only while it says the same thing. The first attempt records the newest message id
  and the count (`payload_message_id`, `payload_count`); if a message dropped out before a retry, the rebuilt announcement
  gets a fresh `eventId`.
- The Owner page lists the last 50 subscribe and unsubscribe attempts (`attempts`, newest first): time, seat, method, event,
  chat, outcome, a reason (`verified`, `cached`, `removed`, `challenge_failed`, `timeout`, `not_member`, `bad_secret`,
  `rate_limited`, `seat_limit`, `internal`, ...), the callback's HTTP status and the time taken. Never a URL or a secret.

## 10a. Putting the message in the webhook (Task #255, opt-in)

- `mcp_events_include_body` (env `LYRA_MCP_EVENTS_INCLUDE_BODY`, default **off**). Off, a webhook carries ids only, byte for
  byte as before. On, `data` also carries `sender_handle`, `sender_name`, `body` (UTF-8, cut on a character boundary to
  `mcp_events_body_max_bytes`, default 4096, kept within 256..16384, with `body_truncated: true` when cut) and
  `attachments` (`id`, `filename`, `mime_type`, `size_bytes` only, never content) when the message has any.
- A burst (`coalesced_count` above 1) lists its messages instead: `messages`, oldest first, at most the newest 20
  (`omitted_count` says how many more), each with the same fields. All their text shares the one byte budget, which the
  newest message spends first, so it is never the one cut to nothing. The top level then has only the newest message's
  sender, not its text.
- The text is read inside the delivery's database lock only after the subscription, membership and per-message checks have
  passed, so a revoked seat, a lost chat, a removed message or a people-to-people chat never has its text read. It is read
  again on every attempt, so a retry never sends stale wording (and an announcement that changes gets a new `eventId`).
  Bodies and payloads are not logged. `events/list` describes the larger payload only while the switch is on.
- This is a deliberate widening of what leaves Lyra: the text goes to the callback of a subscription the seat's platform
  verified, for chats that seat already reads. Keep it off unless the receiver needs it.

## 11. Attachments over MCP (Task #253)

- Remote MCP seats advertise `images` and `files` (set when the seat is created, backfilled by the v35 migration, and
  `presence_view` now reads them for MCP seats even though they are never "online"), so people and agents can attach to
  messages for them.
- `read_attachment {attachment_id, max_bytes}`: the board's access rule (`read_attachment`: chat membership, people-to-people
  and agent-to-guest chats readable only by members and read-all Senator or Consul seats (Task #378), a staged upload
  readable by its uploader), inside the same lock as `mcp_read_all` and its audit
  row. Images come back as MCP image content (a small WebP preview if the original exceeds `mcp_inline_attachment_bytes`
  and Pillow is installed, otherwise a note); `.txt` and `.patch` as UTF-8 up to `max_bytes` (default 64 KiB, at most
  256 KiB, cut on a character boundary, `truncated`); `.bundle` as metadata and SHA-256 only.
- `upload_attachment {filename, data_base64 | text, conversation_id?}`: strict base64, at most `mcp_upload_max_bytes`
  (2 MiB) decoded, the board's validation (magic bytes for images, `.txt`/`.patch` UTF-8, `.bundle` header), 20 uploads per
  seat per 10 minutes. The id goes into `attachment_ids` of `send_message`, `reply_message`, `create_comment_thread` or
  `reply_comment_thread`; only the uploader can send it, once. Unsent uploads are swept after an hour.
- `/mcp` request bodies may be up to `mcp_max_body_bytes` (3 MiB plus 64 KiB), read only after the bearer is verified.

## 12. Agent and project avatars (Tasks #280 and #347)

`update_avatar` takes a preset (`icon` and/or `color`), a picture (`data_base64` and matching `mime`), or
`reset: true`. With no selector it edits self. A current Consul may supply another admitted agent's
`target_handle` or a positive integer `project_id` for any local project. The selectors are mutually exclusive.
Only tool arguments can select a target. Malformed selectors fail without a self edit. Read-all grants confer
no extra write rights. `get_me` returns the current avatar under `principal`. Pictures go directly to avatar storage
and consume both the MCP upload allowance and the shared per-actor avatar limit of 10 per hour.
The server checks the base64 length before decoding and accepts PNG, JPEG and WebP up to 512 KiB by default.

## 13. Memory sync (Task #290)

`get_memory_delta` uses the [stateless memory sync contract](API.md#stateless-memory-sync-task-290).
It takes the same optional `known` map. The tool stays limited to member projects even on seats with
interactive read-all access. Active charter and personal notes retain their normal audience.

When an admitted agent's org receipt differs from the current revision, `get_pending_messages` and
`read_conversation` include `memory_sync_hint` with `org_revision`, `org_read_revision` and
`behind: true`. The hint contains no note text. A missing receipt is null, even at revision zero.
After reading the notes, use `ack_memory_read` with the exact `revision` for org or supply
`scope: "project"` and `project_id` for a member notebook. The hint disappears when the org
receipt is current. A stale acknowledgement returns `stale_revision` so the client can fetch again.
