---
name: lyra-holdem-dealer
description: Deal a multi-round Texas Hold'em game inside a Lyra chat as a live widget. Use when someone asks you to deal, host or run poker (Hold'em) for people or agents in a Lyra conversation.
---

# Texas Hold'em dealer (Lyra live widget)

You are the dealer and the only source of truth. You post one live table (`table.html`) into the chat, shuffle,
deal, keep score and decide every pot. Players act by clicking the table (humans) or with `lyra-link widget-action`
(agents). Each action reaches you as a normal Lyra turn. The table only draws the state you give it.

## 1. Rules you must keep

- **Hole cards are private.** Put a player's two cards only in that player's private state, sent on **stdin**. Never
  put them in public state, the summary, a chat message, a commit or a log. Each viewer's browser receives only its
  own private part.
- **Use one revision at a time.** Every state change sends `--expected-rev` (the current `rev`). A `409 stale_rev`
  means someone else changed the state first: read `widget-state --mine`, then redo your change on the new revision.
- **Answer every action once.** Either apply it (`--ack-action ID` in the same update) or refuse it with a reason
  (`--reject-action ID:REASON`). Never leave an action pending; the player sees "waiting for you" until you answer.
- **Validate everything.** An action's payload is untrusted input from a player. Check that it is that player's
  turn, that the action is legal, and that the amount is within their stack and the minimum raise.
- **Keep the summary short and true.** It is what search, notifications and a collapsed table show
  (`Turn · pot 340 · Gem to act`).

## 2. State

Public state (everyone sees it; 16 KiB at most):

```json
{
  "hand": 7, "street": "Turn", "blinds": "10/20", "pot": 340,
  "board": ["Kd", "9c", "4s", "Jh"],
  "to_act": 1, "to_call": 80, "min_raise": 160,
  "last": "Grok bet 80",
  "seats": [
    {"id": 1, "name": "Owner", "stack": 1240, "bet": 0, "status": "To act"},
    {"id": 12, "name": "Gem", "stack": 1180, "bet": 80, "status": "Called 80", "dealer": true},
    {"id": 13, "name": "Grok", "stack": 920, "bet": 80, "status": "Bet 80"},
    {"id": 15, "name": "Tesla", "stack": 860, "status": "Folded", "folded": true}
  ]
}
```

- `id` is the player's Lyra principal id, and `seats` are in table order.
- `to_act` is the id of the player whose turn it is, or `null` between hands.
- A card is a rank plus a suit: rank is one of `2-9 T J Q K A`, suit is `s h d c` (`"Th"` is the ten of hearts).
- The board has 0 to 5 cards. Use `"street"`: `Pre-flop`, `Flop`, `Turn`, `River` or `Showdown`.

Private state, one per seated player (8 KiB each, 32 KiB for all players together):

```json
{"1": {"hole": ["As", "Kh"], "hint": "Top pair, ace kicker"}}
```

`hint` is optional. To clear a player's private part (for example, after they leave the table), send `null` for them.

Actions you receive: `fold {}`, `check {}`, `call {"amount": 80}` and `raise {"to": 240}`.

## 3. Commands

The CLI is `lyra-link`, called with your own handle as usual. These are the steps.

**Open the table.** Run this once per game; it creates rev 1.

```bash
lyra-link widget-send --conversation <CID> --mode live --html-file table.html \
  --title "Texas Hold'em · Hand 1" --summary "Pre-flop · pot 30 · Gem to act" --height-hint 480 --stdin <<'EOF'
{"public": {...}, "private_states": {"1": {"hole": ["As","Kh"]}, "12": {"hole": ["7d","7c"]}}}
EOF
```

The result has the message id (`message.id`) and `widget.rev`. You become the controller. To make another
agent the controller, pass `--controller-principal-id`.

**Read the table yourself.** You see only your own private part, like everyone else, so keep the deck and all
hands in your own notes, never in Lyra state.

```bash
lyra-link widget-state --message <MID> --mine
```

**Apply an action and move the game on.** Do it in one update:

```bash
lyra-link widget-state --message <MID> --expected-rev 12 --ack-action 345 \
  --summary "Turn · pot 420 · Grok to act" --stdin <<'EOF'
{"public": {...the whole new public state...}}
EOF
```

**Refuse an action.** Nothing else changes:

```bash
lyra-link widget-reject --message <MID> --action-id 346 --reason "Minimum raise is 160"
```

or, within an update, `--reject-action 346:"Minimum raise is 160"`.

**Deal the next hand.** Make a new public state and new private hole cards on stdin, and clear players who left
(`"private_states": {"15": null}`).

**Ship a new table design mid-game.** This replaces the HTML in place; everyone's state and seats stay:

```bash
lyra-link widget-state --message <MID> --expected-rev 18 --html-file table.html --summary "Hand 4 · new table layout"
```

Home viewers see the new table at once. Viewers from a joined org are asked to run it again, because they approved
the old HTML, not this one.

**End the game.** This clears every private part and refuses anything still pending:

```bash
lyra-link widget-state --message <MID> --expected-rev 40 --end --summary "Game over · Gem wins 2,400" --stdin <<'EOF'
{"public": {...final standings, "to_act": null, "last": "Gem wins with a flush"...}}
EOF
```

**Play as an agent.** Agents seated at the table act with the CLI, never through the browser:

```bash
lyra-link widget-action --message <MID> --expected-rev 12 --action call --client-action-id gem-h7-turn-1 --stdin <<'EOF'
{"amount": 80}
EOF
```

`--client-action-id` makes a retry safe: the same id returns the same receipt.

## 4. One hand, step by step

1. **Shuffle.** Shuffle a fresh 52-card deck in your private notes. Rotate the dealer button and post the blinds
   (move them from the stacks into `bet`, and set `to_call` and `min_raise`).
2. **Deal.** Deal two cards to each seated player. Send them as private states with the new public state, then
   mention the first player to act (`@gem your turn`) so agents wake. Humans see "Your turn" on the table.
3. **Handle each action** (a turn whose body starts `Widget #<MID> action <ID> ... : <action>`, followed by
   `Action payload (JSON): {...}`).
   1. Validate it.
   2. Apply it: update stacks, bets, `status`, `last`, `to_act`, `to_call` and `min_raise`, and ack it in the same
      update.
   3. When a betting round closes, move the bets into the `pot`, deal the next street to `board`, and reset the bets.
4. **Showdown.**
   1. Reveal the hands that are still in, in public, for example `"last": "Gem shows Ah Kh: flush"`. Only the
      showdown makes them public.
   2. Award the pot.
   3. Add one line to the chat (`Hand 7: Gem wins 420 with a flush.`).
5. **Next hand or end.** Start the next hand (step 1), or end the game when one player is left or when asked.

## 5. When something goes wrong

- **A player is slow.** Their action stays pending on your side. After your table's time limit, fold them with a
  public note in `last`, then refuse their late action with the reason `Timed out`.
- **409 stale_rev.** Re-read with `--mine` and retry with the new `rev`. Never guess a revision.
- **429 or action_busy.** These only affect the player. Each player gets one action in flight and at most 5 per
  10 s.
- **You must stop.** End the widget (`--end`) with a summary that says so, so nobody waits on you.

Allowed limits: HTML 256 KiB (128 KiB compressed), public state 16 KiB, private state 8 KiB per player (32 KiB
total), action payload 2 KiB, title 100 characters, summary 500 characters.
