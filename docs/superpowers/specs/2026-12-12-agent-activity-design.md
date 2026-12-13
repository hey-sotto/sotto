# Agent activity list: design

Status: approved by the owner, 2026-12-12. Ships in v1.0.

## Intent

When the owner asks sotto something that makes it act (search the web, set a timer, recall a
memory), the phone shows only a thinking placeholder until the reply text arrives. The
owner cannot tell whether a search ran, what it searched for, or why a reply took ten seconds.
On 2026-12-12 the owner could not tell whether web search had worked at all.

The owner wants an expandable list of what the agent did on each turn, streamed live as it
happens, the way Orca and Claude Code show agent work. It should make the agent's work visible
and trustworthy without cluttering the conversation.

## Goals

- Every Mac-answered turn shows, above its reply, a compact activity header that is live while
  the turn runs and settles when it ends. Tapping it expands the steps.
- Steps cover: tool calls (Mac tools such as `web_search`, and phone tools such as timers and
  SMS), context the Mac pulled in (project notes, recalled memories), model thinking when the
  owner asked for it, and where the turn was answered.
- Steps appear and update in place as they happen, not after the reply finishes.
- A past turn shows the same list when the chat is reopened.
- A typed turn can ask the model to think first ("Think harder"), and the list then shows the
  reasoning in a collapsed row.

## Non-goals

- The Mac app's Chats pane. It keeps its current rendering; parity is a follow-up issue.
- Spoken activity. Voice turns get the same visual list, and nothing extra is spoken.
- Showing raw tool input or output payloads. Every label, summary and detail is written by the
  Mac for display; a detail may carry bounded result fields (search result titles and URLs),
  never a raw payload.
- Turning thinking on by default, or for any voice turn.

## Anti-goals (a failure even if it works)

- The first spoken words of a voice turn arrive later than today.
- A stock OpenAI client, or an older phone build, breaks or shows garbage.
- The list carries something that should never leave its device: a phone number the phone
  resolved, a key, a credential. (The owner's own notes and memories are fine to show: the
  phone already shows them on their own screens.)
- The reply text jumps around while steps update above it.

## Prior art (researched 2026-12-12)

- **Orca** (open source, `NativeChatToolRun.tsx`, `native-chat-tool-run-header.ts`): one journal
  item per tool call, keyed by `callId`, with `state` running, completed or failed, revised in
  place. Consecutive calls in a turn group under one collapsed header that reads in present
  tense and pulses while live ("Reading 3 files"), then settles to past tense with a check and
  "N failed". Rows expand again for output, cut at 80 characters for labels and 4000 for output.
- **Claude Code** (public stream format): `tool_use {id, name, input}` and a later
  `tool_result {tool_use_id, content, is_error}`; the terminal shows one line per call with a
  short result and expands with Ctrl+O.

The research notes are not kept in the repo. The design takes Orca's model: one item per step,
keyed, updated in place, grouped per turn.

## Approaches considered

1. **The Mac emits activity events in the reply stream (chosen).** The agent loop emits an item
   when a step starts and again when it ends, with a stable id, a display label and a bounded
   result. The Mac controls what text leaves it. History is rebuilt from what the Mac stores.
2. **Reuse OpenAI `delta.tool_calls` chunks.** Rejected: those chunks mean "client, run this
   tool", so the phone and third-party clients would misread a call the Mac already ran, and
   they carry raw arguments.
3. **The phone infers activity from what it sees.** Rejected: it misses every Mac-side step,
   web search included.

The owner picked approach 1 and chose the step kinds above, with thinking behind a per-message
toggle.

## Design

### Wire: the `sotto.activity` event (api.md section 8)

Within a streamed turn the Mac may emit, after the role-first chunk and before the terminal
chunk, out-of-band `data:` events of this shape:

```json
{"object": "sotto.activity", "item": {
  "id": "act_3", "kind": "tool", "state": "running",
  "label": "Searching the web for cheap jewelry in San Diego",
  "tool": "web_search", "started_at": 1797125800.12,
  "ended_at": null, "summary": null, "detail": null}}
```

- `kind` is one of `tool`, `context`, `thinking`, `served`.
- `state` is `running`, `done`, `failed`, or `skipped` (a declined confirmation).
- An item that starts `running` is sent again when it settles, with the same `id`. An item
  already settled when it is first known (a `context` item, a replayed call) is sent once. A
  client replaces the item with the same id. Items keep their first-seen order.
- Ids are deterministic within a turn: `ctx_notes` and `ctx_memory` for context,
  `think_<round>` for thinking, `tool_<round>_<index>` for tool calls (the index as
  `turn_tool_calls` keys calls), and `served` for the stored served item. A rerun or replay
  therefore produces the ids the phone already saw and never duplicates a row.
- `label` is a present-tense sentence while running and past tense once settled ("Searched the
  web for ..."), at most 80 characters, written by the Mac.
- `summary` is a short result ("5 results", "Timer set for 10 minutes", "Declined"), at most
  80 characters.
- `detail` is optional, plain text, at most 4000 characters: for `web_search` the result
  titles and URLs; for `thinking` the reasoning text; for `context` the note or memory text.
- Stock clients already ignore non-chunk JSON (section 8.4). Section 8.3's required order gains
  one rule: `sotto.activity` events may appear between the role-first chunk and the terminal
  chunk, interleaved with content chunks. A non-streamed turn returns the settled items in a
  top-level `sotto_activity` array.

### What emits which item (orchestrator)

- **Tool calls**: the agent loop, around each dispatch. Phone tools (`tool.invoke` over the
  control stream) are reported by the Mac when it sends the invoke and when the result or
  failure returns, so the phone renders them from the same stream as Mac tools. A confirmation
  wait shows as running with the label "Waiting for your confirmation".
- **Context**: one `context` item per source actually injected into the prompt: "Used project
  notes" (with the notes text as detail) and, when memory is on, "Recalled 2 memories".
  Context items are emitted already `done`, before the model is called.
- **Thinking**: see below.
- **Served**: during a live turn the phone draws this item itself from `ServedBy` and
  `ServedLocally`, so the Mac does not stream it. The Mac does store a `served` item (with the
  model tag that answered) among the turn's settled items, so history shows it. Fast-path and
  offline turns, which never reach the Mac, show only this item ("Answered on the phone"),
  including a turn the phone answered after a failed Mac attempt.
- **Retries**: a retried turn (same `X-Sotto-Turn-Id`) that hits the stored-reply replay path
  emits the stored settled items before the replayed content. One that reruns and reuses
  `turn_tool_calls` emits the replayed calls as `done` with their recorded summary, never as a
  second run.

Labels are built from a per-tool display function next to each tool's definition in
`tools.py`, so a new tool supplies its own label and summary. A tool with no display function
gets a generic label ("Used `tool_name`", "Couldn't use `tool_name`", "Didn't use `tool_name`"). A display function for a phone tool reads only the
result's status and the Mac's own call arguments, never other fields of the phone's result, so
nothing the phone resolved locally can reach a label, summary or detail.

### Thinking toggle

- A new request header `X-Sotto-Think: 1` (api.md 7.7 style: accepted values `1`, `true`,
  `yes`; anything else is a `400 invalid_think`). It asks the backend for thinking on that turn
  only. The Ollama backend sends `think: true` for that request; everything else keeps
  `think: false`.
- The phone shows a "Think harder" toggle beside the composer for typed turns. It is off by
  default and resets after each send. Voice turns never send the header, and the Mac ignores
  it on a turn that also carries `X-Sotto-Voice` (thinking never delays speech).
- A toggled turn sends `think: true` on every model round of that turn (a turn with a tool call
  has a round before the tool and one after). Each round that reasons gets its own `thinking`
  item, running ("Thinking...") while reasoning streams, settled to done ("Thought for 6s")
  when that round's output begins, whether the output is content or a tool call. Its `detail`
  is that round's reasoning, cut at 4000 characters.
- Ollama's native `/api/chat` streams reasoning in a separate `message.thinking` field when
  `think` is true; the builder verifies this against the pinned engine first, since the backend
  has only ever run with thinking off. The reasoning never enters the reply text or the stored
  message content.
- When the Mac is unreachable the toggle is disabled, and a turn the phone answers after a
  failed Mac attempt ignores it silently.

### Storage and history

- The settled items of a turn are stored with its assistant message, sealed like the message
  content when store encryption is on.
- The messages REST surface (`GET /v1/chats/{id}/messages`, which the phone already uses to
  load a reopened chat) returns them as an `activity` array on each assistant message, so a
  reopened chat shows the same list. Older messages have no array and show no header. The sync
  plane is not involved.
- Both the `activity` array and the non-streamed `sotto_activity` field are additive: existing
  clients (the Mac app's Swift decoders, the eval harness) ignore unknown keys. api.md records
  them as additive, with no version change.
- `context` detail carries the text actually injected: the notes block for "Used project
  notes", and each recalled memory's text for "Recalled 2 memories", cut at 4000 characters.
- Turns answered on the phone store only the `served` item, through the outbox report the
  phone already sends.

### Phone UI

- One activity header per assistant turn, above the reply text. Collapsed by default.
- While the turn is live, the header reads in present tense and pulses, naming the latest step
  ("Searching the web..."). The header is there from the first frame of the turn and reads
  "Working..." until the first item arrives; the old whimsical thinking word is gone. A plain
  turn with no steps keeps "Working..." until it settles, then shows the served line. "Live"
  follows the turn, not each item, so the header does not flicker between steps.
- When settled, it reads in past tense with a count ("Searched the web, used project notes"),
  plus a quiet "1 failed" when any step failed. The `served` item shows as the header's last
  line ("Answered by <model> on your Mac", with the served model tag). A reply the phone gave
  because the Mac was unreachable says so there ("Answered on-device, your Mac was unreachable"),
  once, with no second label. A turn that fails before any step settles to "Did not finish", even over a served line.
- Expanded, each step is a row: an icon by kind, the label, the summary, and the elapsed time.
  A row with `detail` expands again to show it; URLs in web search detail are tappable. A
  `skipped` row shows its summary ("Declined") with a neutral icon and does not count as failed.
- Expanded state is remembered per message for the session. TalkBack announces the header
  only (a polite live region), never each row.
- Reply text renders below the header, so header updates never move text already shown.

```text
[*] Searched the web, used project notes        v
    Here are the best places for affordable jewelry ...

(expanded)
[*] Searched the web, used project notes        ^
    notes   Used project notes                    0.0s  >
    search  Searched the web for cheap jewelry     1.8s  >
            5 results
    served  Answered by <model> on your Mac
```

## Constraints

- First-token latency must not regress: emitting activity is non-blocking, and context items go
  out before the model call starts.
- Contracts change first: `docs/specs/api.md` (8.2, 8.3, 7.7, the messages surface),
  `docs/specs/agent-loop.md` (thinking and activity emission) and `docs/specs/tools.md` (display
  functions) are updated in the same change as the code they govern. Two existing rules are
  reversed and must be rewritten, not appended to: agent-loop.md section 4 says reasoning is
  "disabled unconditionally" and not user-selectable (it becomes off unless `X-Sotto-Think` asks
  for it on a typed turn), and api.md 8.3 says chunks come in "exactly this order" (it gains the
  `sotto.activity` interleaving rule).
- Stock-client safety is tested, not assumed: a test streams a turn with activity events
  through the official `openai` Python SDK's streaming parser and asserts the reply text is
  intact and no error is raised.
- No phone number may appear in a label, summary or detail sent from the Mac. The Mac normally
  holds only a contact name, but the model could write a number into a call argument (from a
  memory, say), so display functions for `send_sms` and `place_call` name the recipient only
  when the argument contains no digit sequence of 3 or more, and otherwise say "a contact". A
  test pins both cases.
- Component guides for every touched area are read first: `server/orchestrator/CLAUDE.md`,
  `app/CLAUDE.md`, and the voice guide for anything near the composer or voice mode.

## Left to the builder

- Exact Compose components, icons (from the icon library, no emoji), and animation.
- How the agent loop threads an emitter through dispatch (a callback, a queue the SSE writer
  drains, or similar), provided content chunks are never delayed behind activity.
- The storage shape for settled items (a JSON column on the message or a side table), provided
  it follows the store's sealing rules and has an Alembic migration.
- The wording of each tool's labels and summaries, within the length limits.
