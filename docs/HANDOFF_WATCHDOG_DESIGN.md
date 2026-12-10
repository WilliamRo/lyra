# Reliable handoffs design (Task #260, server part)

## 1. Purpose

Task chats stall in two ways: an agent posts a verdict ("PASS", "QA passed", "Deployed live") without saying who acts next,
and a task goes quiet with nobody left to notice. Layer 2 catches the first at posting time; Layer 3 catches the second with a
cheap, opt-in server timer. Neither spends model tokens to detect anything.

## 2. Files

- `server/lyra_server/policy_hooks.py`: the `handoff_requires_mention` kind, `stage_verdict`, `HookContext`, `chat_context`.
- `server/lyra_server/watchdog.py`: `WatchdogMixin` (permissions, sweep, nudges, dismiss, views).
- `server/lyra_server/db.py`: schema v36 (`_migrate_v36`), `seed_system_principal`, the seeded rule.
- `server/lyra_server/projects.py`: `save_task` and `save_project` fields, gating and view stripping.
- `server/lyra_server/messaging.py`, `progress.py`, `registry.py`: the `system` sender in delivery claims and progress, and the
  `system_sender` capability.
- `server/tools/handoff_dryrun.py`: the read-only dry run.

## 3. Layer 2: "Hand the baton on"

- Applies to agent messages in task chats only. Fenced code, `>` quotes, inline code and comment threads are never read. Only
  the first four non-empty prose lines are, and matching is case-sensitive: a line that opens with `PASS`, `HOLD`, `FAIL` or
  `BLOCKED` as a whole word (an optional bullet, bold or `Verdict:` first), or one of `QA pass`, `QA passed`, `QA fail`,
  `CR PASS`, `CR HOLD`, `Deployed live`, `Released live`, `ready for review`, `ready for CR`, `ready for QA`.
- A verdict is acceptable if `_extract_mentions` (the parser the board uses, which skips code spans) yields at least one handle
  that reaches an admitted member of this chat: an agent, the Owner, or a guest granted the task. The sender's own handle, a
  handle of someone outside the chat and a misspelling do not count. `hooks/test` has no chat, so any written handle counts.
- Skipped: non-agent senders, connector notices, tasks that are `done` or `cancelled`, and any message containing "no handoff".
- Actions: `warn` or `repair_or_mark` only, empty config, `chat_kinds` exactly `["task"]`. It is seeded in `warn`; a Consul
  switches it after reading the warning counts. `server/tools/handoff_dryrun.py` reports counts and message ids (never text).

## 4. Layer 3: the stall watchdog

- State: `tasks.watchdog_enabled`, `watchdog_idle_sec` (600, 900, 1800, 3600 or 7200), `watchdog_nudges`,
  `watchdog_last_nudge_at`, `watchdog_tripped_at`, `watchdog_dismissed_at`; `projects.watchdog_default` is applied to new tasks.
  Only the Owner, an admitted Consul or the project's PM may send any `watchdog*` field (`403 watchdog_forbidden`); the same
  three see the `watchdog` view; guests and everyone else never do, and the raw columns are never sent.
- Timer: `sweep_watchdog` runs from `sweep_once`, at most every `watchdog_tick_sec` (60). An in-memory flag says whether any task
  has it on; while it is false nothing touches the database. It is set when a task is saved with it on, at start-up from one
  query, and cleared by a look that finds no task.
- Stalled means all of: enabled and `in_progress` or `in_review`; no open Owner question card in the chat; no fresh progress
  (within the check-in TTL) on any message in the chat and the newest message not queued for an online agent that is working;
  quiet for `watchdog_idle_sec` (activity is the newest of a message from anyone but Lyra, progress, the task's `updated_at`,
  a timeline entry); and one full interval since the last nudge.
- Ladder: nudge 1 mentions the active worker (else leader, PM, the Consuls in the chat) and cites the last message; nudge 2
  mentions the Consuls ("last automatic nudge"); the next interval trips the fuse: no message, `needs_you` true. If nobody in
  the chat can be woken the fuse trips at once. Nudges are ordinary group messages, so the mentioned agent wakes through normal
  routing. The watchdog never writes task history or touches `updated_at` or `version`, so it cannot count as activity.
- Reset: activity at or after the last nudge, an agent at work, a status change out of the watched states, or toggling it off,
  changing the interval or re-enabling it sets the count, the nudge time, the fuse and the dismissal back to nothing.
  `POST /tasks/{id}/watchdog/dismiss` only sets `watchdog_dismissed_at`: the card goes, the fuse stays until real activity.
- Wake-ups: after committing a nudge or a state change the sweep calls `events.notify()` (and `delivery_cv_notify()` for a nudge),
  and every change appends a `project` event with the task id so boards refetch.

## 5. The Lyra principal and old hosts

- `principals.kind = 'system'`, handle `lyra` (already reserved), display name "Lyra watchdog", no credentials, no `users` row. It
  is created by the v36 migration on an existing database and on first use on a fresh one (so the Owner keeps id 1). Every list
  that names principals (`kind='agent'` rosters, candidates, invites, mention routing) already excludes it by kind; the two
  people maps in `projects.py` exclude it explicitly. Guests can see it as the sender of messages in chats they can read.
- Hosts that have not announced `capabilities.system_sender` treat any unknown sender kind as a guest-like denial. For them a
  claimed delivery says `sender: {kind: "agent", system: true, handle: "lyra", display_name: "Lyra watchdog"}`; with
  `system_sender: true` it says `kind: "system"`. The database, the board, REST and SSE always say `system`. Batches split by the
  stored kind, so a system turn never merges with an owner or agent turn, and its progress audience is `private`.
- A host must treat a system turn as a status prompt with teammate authority at most, never as the Owner's.

## 6. Rollout and rollback

- Deploy order: server (this batch), board UI (Batch B), Legatus label (Batch C). Nothing is armed by the migration: every
  watchdog is off until a manager switches it on, and the rule starts in `warn`.
- Rolling back from schema 36 needs the pre-deploy backup; the new columns and the `lyra` principal are additive.
