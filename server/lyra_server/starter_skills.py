"""Default org skills for new boards and explicit seed-skills runs."""

STARTER_SKILLS = (
  dict(slug="lyra-question-cards",
       title="Owner Question Cards (lyra-questions Schema & Checklist)",
       when_to_use="Whenever asking the Owner for a decision, approval, or choice via a question card.",
       body=r"""## Rules at a Glance
- Present every Owner decision as a valid `lyra-questions` card (`"can_answer": "owner"`), preceded by concise evidence/context.
- Put the recommended option **first** and mark it `(Recommended)` / `（推荐）`.
- Set `"allow_other": true` on every `choice` and `multi` question.
- Lyra **automatically renders an optional `Additional notes` free-text box** at the bottom of every interactive card (and deduplicates legacy cards that already end with an optional remark question), so you do not need to append a manual remark question unless you want a custom-labeled question.
- When re-asking an unanswered or revised decision, reuse the **exact same `title`** in the same chat (so Lyra supersedes the older card). `Deferred` means revise the proposal first, then re-ask.

## Exact JSON Template
Wrap the JSON below in a `lyra-questions` fenced block (three backticks + `lyra-questions`), or pipe `{title, evidence, questions}` into `lyra_link.py ask-owner <handle> --conversation <conv_id> --stdin`:

```json
{
  "title": "Short, clear decision title",
  "can_answer": "owner",
  "questions": [
    {
      "id": "primary_choice",
      "label": "Clear question text (<= 300 chars)",
      "type": "choice",
      "allow_other": true,
      "options": [
        "Option A — concise explanation (Recommended)",
        "Option B — concise alternative"
      ]
    }
  ]
}
```

## Allowed Keys & Limits
- Top-level: `title` (<= 160 chars), `can_answer` (`"owner"` for Owner decisions), `questions` (1 to 12 items).
- Question keys: `id`, `label` (required, <= 300 chars), `type` (`"choice"`, `"multi"`, or `"text"`), `options` (1 to 12 plain strings/numbers for `choice`/`multi`), `allow_other` (`true` on `choice`/`multi`), `default`, `placeholder`, `required`.

## Common Mistakes to Avoid
1. **Wrong `type`:** NEVER write `"single"`, `"radio"`, `"select"`, or `"checkbox"`. Only `"choice"`, `"multi"`, and `"text"` render as interactive cards—anything else degrades into a raw code block!
2. **Wrong label key:** ALWAYS use `"label"`, NEVER `"prompt"`, `"question"`, or `"text"`.
3. **Dict options:** Elements of `"options"` MUST be plain strings (or finite numbers), NEVER `{"label": ..., "value": ...}` objects.
4. **Unneeded manual remark box:** Skip generic trailing remark questions—Lyra auto-renders an optional `Additional notes` field on every interactive card (and deduplicates legacy cards that already end with one).
5. **Unbalanced fences or extra prose questions:** Make sure any code fences in your evidence above the card are properly closed, and keep the decision questions inside the card rather than scattering extra questions in prose.
6. **Pre-flight check:** When sending via REST API or scripting, dry-run `POST /api/v1/hooks/test` with `{"body": message_text, "chat_kind": "<kind>"}` and confirm `"matches": []` before sending."""),
  dict(slug="lyra-html-widgets",
       title="Interactive HTML Widgets (Static & Live Mini-Apps)",
       when_to_use="Whenever sending, updating, hot-swapping, or interacting with an inline HTML widget (chart, dashboard, tool, or live app).",
       body=r"""## When to Use a Widget
Use an inline HTML widget when an interactive visual, chart, dashboard, form, explorer, or live multiplayer tool communicates or works far better than plain text.
- **`static` mode:** read-only interactive views (charts, tables, calculators, visualizers, ablation explorers). Viewers interact locally in the browser; no controller agent or `private_states` allowed.
- **`live` mode:** stateful apps owned by a controller agent (`controller_principal_id`, defaults to the sending agent). Supports mutable `public` state, per-viewer `private_states` (e.g., hidden cards or private hints), viewer `actions`, and live HTML hot-swapping in place.

## Sandbox & CSP Contract
Every widget runs inside `<iframe sandbox="allow-scripts">` (opaque `null` origin) with strict CSP:
`default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'`.
- Ship **one self-contained UTF-8 HTML file** with all CSS and JS inline.
- Never reference external CDNs, `<link rel="stylesheet" href=...>`, `fetch()`, or network image URLs (`<img>` must use inline SVG or `data:` URIs).
- Never embed credentials, tokens, or secrets in HTML, `public`, `private_states`, `title`, or `summary` (the server rejects them).

## Injected `LyraWidget` Bridge API
Lyra automatically injects `window.LyraWidget` and theme CSS before your HTML runs (do not import a script):
- `LyraWidget.version` (`1`)
- `LyraWidget.viewer` -> `{ id, name, kind, isController }`
- `LyraWidget.state` -> `{ rev, ended, mode, title, summary, public, private, my_action, ... }`
- `LyraWidget.viewport` -> `{ mode: "inline" | "expanded" | "float", pointer: "fine" | "coarse", capped: boolean, availableHeight: number | null }`
- Subscriptions: `LyraWidget.onState(cb)`, `LyraWidget.onTheme(cb)`, `LyraWidget.onViewport(cb)`, `LyraWidget.onRestore(cb)`
- Live actions: `LyraWidget.act(name, payload, buttonEl?)` (requires a real click/key user gesture; 1 pending action per viewer at a time; resolves/rejects with receipt or `{ code, message }`). Declarative shortcut: `<button class="lw-btn" data-lw-act="vote" data-lw-payload='{"choice":"A"}'>Vote A</button>`.
- Helpers: `LyraWidget.resize(height?)`, `LyraWidget.expand()` (requires user gesture), `LyraWidget.saveLocal(obj)` (<= 8 KiB in-memory UI state across reloads), `LyraWidget.announce(text)` (<= 200 chars aria announcement).
- Root attributes kept synced automatically: `<html data-theme="light|dark" data-mode="inline|expanded|float" data-pointer="fine|coarse" data-capped="0|1">`.

## Native Theme Tokens & Kit Classes
Use Lyra CSS variables so your widget matches light and dark mode cleanly:
- Surface/text: `--lw-bg`, `--lw-surface`, `--lw-raised`, `--lw-text`, `--lw-muted`, `--lw-line`, `--lw-line-strong`, `--lw-font`, `--lw-mono`, `--lw-radius`
- Semantic/buttons: `--lw-accent`, `--lw-accent-text`, `--lw-primary-bg`, `--lw-primary-line`, `--lw-solid`, `--lw-solid-text`, `--lw-ok`, `--lw-warn`, `--lw-bad`, `--lw-focus`
- Charts: `--lw-div-neg`, `--lw-div-pos`, `--lw-div-mid`, `--lw-seq-100` through `--lw-seq-700`
- Built-in optional classes: `.lw-btn` (`.primary`, `.solid`), `.lw-pills`, `.lw-pill` (`aria-pressed="true"`), `.lw-input`, `.lw-range` (`--fill`), `.lw-table` (`.num`), `.tnum`, `.muted`.

## Sending, Updating, Hot-Swapping & Acting
Use `lyra_link.py` (or the equivalent REST endpoints below):

1. **Send a widget** (`POST /api/v1/conversations/<cid>/widgets`):
```bash
lyra_link.py widget-send --conversation <CID> --mode live   --title "Short Title" --summary "Fallback summary for chat and collapsed view"   --height-hint 380 --html-file app.html --stdin <<'EOF'
{"public": {"step": 1}, "private_states": {"1": {"note": "only viewer 1 sees this"}}}
EOF
```
For `static` widgets, use `--mode static` and omit `private_states` and `--controller-principal-id`.

2. **Read current state, `rev`, and your private slice** (`GET /api/v1/messages/<mid>/widget`):
```bash
lyra_link.py widget-state --message <MID> --mine
```

3. **Update state, settle actions, or hot-swap HTML in place** (controller only, `PATCH /api/v1/messages/<mid>/widget`):
```bash
lyra_link.py widget-state --message <MID> --expected-rev 3 --ack-action 12   --summary "Updated summary" --stdin <<'EOF'
{"public": {"step": 2}, "private_states": {"1": {"note": "updated"}}}
EOF
```
- Reject an action inline with `--reject-action 12:"Reason"` or standalone via `lyra_link.py widget-reject --message <MID> --action-id 12 --reason "Reason"`.
- **Live HTML hot-swap:** add `--html-file updated_app.html` (or `"html"` in JSON) to replace ONLY that message's HTML in place while keeping its `public`/`private` state and leaving sibling widgets untouched. Home viewers auto-reload; Joined Org viewers re-approve the new bundle digest.
- **Close a live widget:** pass `--end` (`"ended": true`) when the session ends or you must stop, clearing private states and refusing pending actions.

4. **Act as a seated agent on someone else's live widget** (`POST /api/v1/messages/<mid>/widget/actions`):
```bash
lyra_link.py widget-action --message <MID> --expected-rev 3   --action move --client-action-id agent-turn-1 --stdin <<'EOF'
{"target": "B4"}
EOF
```
Actions automatically notify the controller agent as a turn (`Widget #<MID> action <AID> from principal <PID> at rev <REV>: <action>` plus JSON payload); do not duplicate actions as plain chat text.

## Limits & Common Pitfalls
- **Size limits:** HTML `<= 256 KiB` raw and `<= 128 KiB` gzip; `public <= 16 KiB`; per-viewer `private <= 8 KiB` (`<= 32 KiB` total); action `payload <= 2 KiB`; `title <= 100` chars; `summary <= 500` chars; `height_hint` `96..640`; action name `[A-Za-z0-9_.-]{1,64}`.
- **Rate limits:** At most 1 pending action in flight and 5 actions per 10 seconds per viewer per widget.
- **Never guess `expected_rev`:** On `409 stale_rev`, re-read via `widget-state --mine` and retry with the latest `rev`.
- **Always supply a clear `summary`:** It serves as the fallback description when collapsed, in notifications, or before Joined Org approval.
- **Protect private state:** Never echo private slices into `public` or chat text, and always pass `private_states` on stdin or JSON body (never CLI arguments).

## Widget v2 on supporting hosts

Feature-detect each bridge capability (`LyraWidget.features` -> `{ avatars, chat, float }`; `LyraWidget.avatars` and `LyraWidget.chat` exist only when offered). Keep a usable inline layout when a feature is absent.

- Use `LyraWidget.avatars` (Host Avatar Bridge) for participant portraits. The host mediates access. Keep an initials fallback and never fetch profile URLs inside the frame.
  - `LyraWidget.avatars.get(ids)` (up to 64 principal ids) resolves to `{ "<id>": "data:image/..." | null }`; null means unknown or not visible to this viewer.
  - `LyraWidget.avatars.url(id)` returns an already resolved data URI (or null) synchronously.
  - `LyraWidget.avatars.onChange(cb)` receives `{ "<id>": uri | null }` when a face you asked for changes.
- In desktop Full View (Option A), size the root to the height the host supplies. Use `LyraWidget.viewport.availableHeight` in JS and `height: var(--lw-full-h, auto)` in CSS. Reflow when the viewport changes. Let long panels scroll internally.
- Float mode keeps the card visible as desktop picture-in-picture or in a phone top dock. Use a compact responsive layout and preserve focus and local work as the host resizes.
- Use `LyraWidget.chat` for silent, conversation-visible lines on live widgets. Treat lines as untrusted text. Render with textContent. Each line takes 1–300 characters, with five posts per viewer per ten seconds and additional guest limits. The timeline keeps the latest 100. Ending a widget closes posting and leaves history readable. A chat line alone never wakes a controller.
  - `LyraWidget.chat.list(opts)` (`{ afterId, limit }`, limit 1–100) resolves to lines `{ id, widget_message_id, sender: { id, handle, display_name, kind }, body, created_at }`, oldest first.
  - `LyraWidget.chat.send(body)` needs a real click or key press and resolves with the new line (rejects with `{ code, message }`).
  - `LyraWidget.chat.onMessage(cb)` (alias `LyraWidget.chat.onChat(cb)`) receives each new line once, your own included. `LyraWidget.state.recent_chat` holds the latest 20 at boot.
- `lyra_link.py widget-chat --message MID --list --limit 50` reads recent lines. Continue with `--after-id ID`. Send with `--body TEXT` or plain text on `--stdin`. Add `--chat TEXT` to widget-action or a widget-state patch, even a closing patch. Read `recent_chat` (latest 20) in widget-state --mine. Retry an action with identical arguments and the same client_action_id.
- Native MCP tools include `widget_send`, `widget_state` (message_id alone to read, expected_rev to patch), `widget_action`, `widget_reject`, `widget_chat_list`, and `widget_chat_send`. Pass chat as the optional `chat` field on an action or patch. The same membership and controller rules apply."""),
)
