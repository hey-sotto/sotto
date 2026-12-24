# Fast path for simple voice requests

Date: 2026-11-06. Status: approved by the owner on 2026-11-25.

## Why

A phone tool request such as "set a timer for five minutes" costs two model passes on the Mac (one to emit the
tool call, one to phrase the reply) plus a round trip to the phone: about 3.5 s to the first spoken word with a
warm prompt cache, and nothing at all when the Mac is out of reach (the on-device Gemma fallback has no tools).
Timers, alarms, the flashlight, media keys, the battery, and the time are the requests people make most often,
and they are exactly the ones Sotto already runs without asking: `set_timer`, `set_alarm`, `get_battery`,
`media_control`, and `toggle_flashlight` are all `low` risk and never confirmed by default (docs/specs/tools.md
sections 5 and 6), and the time needs no tool.

The research report of 2026-10-31 (shared with the owner, not in the repo) found that every shipping assistant
answers these without a large model, and that the open system closest to Sotto (Home Assistant Assist) puts a
strict whole-sentence template matcher in front of its LLM. It tried a lenient matcher in front of an LLM,
removed it in May 2026 for "incorrect matching", and kept its later lenient matcher off the LLM-backed path. A
probe of an embedding router scored "should I text mom that I'm on my way" and "don't set a timer for 5
minutes" closer to the matching commands than real paraphrases were.

## Goals

1. A spoken request in the covered set is carried out and answered on the phone in under 1 s after the
   recognizer's final transcript, with or without a link to the Mac.
2. A request outside the set, or one the matcher is not sure of, reaches the Mac exactly as today and no slower.
3. When the Mac model calls one of the covered tools for a simple request, it replies from a template instead of
   running a second model pass.
4. Chats and the audit trail stay coherent: a phone-handled exchange appears in its chat on the Mac and, when the
   owner keeps an audit, in the audit trail, including after time offline.

## Non-goals

- A lenient or fuzzy matching tier, and any on-device model or router (options B and C of the research).
- New tools. There is no cancel-timer, named-timer, volume, or date tool, so none of those is covered.
- Shortening the recognizer's endpoint (the 1.4 s of trailing silence sherpa-onnx waits before a final
  transcript, `EndpointConfig()` in `app/.../voice/SttDecoding.kt`), and matching on streaming partials. Both
  are separate, measured work.
- Languages other than English.
- Sync of chats and messages over `sotto/sync/1` (#434). This work uses REST like the rest of the chat surface.

## Anti-goals (a failure even if it works)

- **A wrong device action.** One false match in the near-miss gate (Evaluation) blocks the change.
- **A non-matching request made slower.** The matcher's cost and any record-keeping on a non-matching turn must
  stay inside the budget in Evaluation; nothing on that path waits on the network for the fast path's sake.
- A fast-path exchange missing from its chat on the Mac once the link is back.
- A fast path for any `medium` or `high` tool, or for any call whose confirmation is set to `always`.
- Any change to the system message, or any per-turn value placed in it (#452).

## Decided by the owner

Verbatim: "A + D: strict phone templates. A strict, whole-sentence template matcher on the phone covers timers,
alarms, battery, flashlight, media and the time, for under 1 s and offline. Anything with negation or an extra
clause goes to the Mac. The Mac also replies from a template instead of running a second model pass when it uses
one of those tools. Texts and calls stay on the Mac with confirmation."

The owner rejected a lenient matcher (B), an on-device model or router (C), and a Mac-only change (D alone).
- Media commands answer with an earcon on success and no speech; only a failure gets a short spoken reply
  (decided 2026-11-25).

## The design

### 1. The phone matcher

**Where it runs.** On the final transcript of a spoken turn, in `ConversationViewModel` (`app/.../chat/`), before
the turn is handed to the chat client. Today the voice loop's final-text effect in `rememberVoiceLoop`
(`app/.../ui/conversation/VoiceModeScreen.kt`) sets the draft, asks `refusedSpokenTurn`
(`VoiceLoopChatRules.kt`), and sends `ConversationIntent.Send(voice = true, turnId = ...)`. The send intent gains
the utterance's raw transcript, and the view model tries the fast path first. On a match it appends the user
message and a finished assistant message, bumps `turnsStarted`, and never calls the client, so the loop's
existing reply effect speaks the reply with no new speaking path. The fast-path check runs before
`refusedSpokenTurn`, so a timer works offline even with no on-device model installed.

**What it matches.** The corrected raw recognizer text: `OnDeviceDictation` already computes it as `rawFull`
(after `SpeechBias.correct`, before punctuation and truecasing) and then discards it. `DictationState` gains it as
a new field next to `finalText`. The matcher does not read `finalText`: punctuation and case there are a second
model's guess, and the zipformer writes numbers as words, which the grammar expects.

**Steps, all in a pure JVM class with no Android types:**

1. **The shared screen** (section 4): normalize, strip one polite prefix and one polite suffix, cap the length,
   and decline on any word from the veto list below. The Mac runs the same screen for its template replies, so
   it is defined once, in section 4.
2. **Contact names.** Any remaining word that equals a word of a contact's name or nickname in the capture's
   contact book declines. The book is the one `ContactSpeechBiasSource` already reads per capture
   (`voice/bias/SpeechBias.kt`); without `READ_CONTACTS` this step has nothing to check and steps 1 and 3 still
   hold. It exists for the names that are also grammar words: with a contact called Will, "will you pause"
   still works (the prefix is stripped first) but nothing else containing "will" does.

   Only short names count. Each name or nickname is read on its own: one of more than two words ("Happy Time
   Dental", "The Home Depot", or a full or titled personal name) contributes no words, so such a name never vetoes
   "what time is it". A two-word business name still can. A name of one or
   two words contributes its words minus a short list of template function words (the, a, my, for, on, it, ...)
   that no one is named. Slot and command words (minutes, five, skip, torch, time) still decline when they come
   from such a name. The rule is `screen.contact` in `docs/specs/fast-path.json`, and a contact decline is
   logged as the `CONTACT` step (intent only, never the word or the name).
3. **Grammar.** The remainder must equal one template below, whole. No wildcards, no skipped words. If two
   templates match with different results, decline.
4. **Bounds.** Every slot must parse and land in range (below), or decline.

**Veto list** (used by the shared screen on both sides). It must share no word with the templates; a unit test
fails the build if it does.

| Group | Words |
| --- | --- |
| Negation and undoing | not, no, never, nothing, none, nobody, neither, nor, without, cancel, undo, delete, remove, disable, and any word ending in `n't` or spelled without its apostrophe (dont, cant, wont, didnt, doesnt, isnt, shouldnt) |
| Hedges and fillers | maybe, perhaps, probably, possibly, might, should, could, would, shall, must, guess, think, wonder, suppose, sure, actually, wait, hmm, um, uh, er, like, kind, sort, about, around, roughly, approximately, else, instead |
| Extra clauses | or, but, then, also, plus, after, before, until, till, while, when, whenever, if, unless, because, since, so, once, again, too, as, than, whether, though, although, otherwise, except, and (allowed only in the two duration forms that name it) |
| Questions about the action | why, who, whom, whose, which, where, did, does, was, were, can, will, need, want, mean, long, many, often |
| Other people and other tools | text, texting, call, calling, message, messages, send, email, remind, reminder, ask, say, said |
| References | you, your, he, she, they, them, him, her, his, their, we, us, our, that, those, these |
| Other times and amounts | today, tonight, tomorrow, yesterday, the weekday names, weekend, weekdays, every, daily, each, week, month, later, earlier, ago, from, couple, few, several, some, more, less, extra, another, other |

**Templates.** `(a | b)` is one of, `[x]` is optional, `{slot}` is defined below the table.

| Intent | Tool and arguments | Templates (the whole remainder) |
| --- | --- | --- |
| Timer | `set_timer {duration_seconds}` | `(set \| start) [a \| an] timer for {duration}` · `(set \| start) a {count} {unit} timer` · `timer for {duration}` · `{count} {unit} timer` |
| Alarm | `set_alarm {time: "HH:MM"}` | `(set \| make) [an] alarm (for \| at) {clock}` · `alarm (for \| at) {clock}` · `wake me [up] at {clock}` |
| Flashlight | `toggle_flashlight {on}` | `(turn \| switch) (on \| off) [the \| my] {light}` · `(turn \| switch) [the \| my] {light} (on \| off)` · `[the] {light} (on \| off)`, where `{light}` is `flashlight`, `flash light`, or `torch` |
| Battery | `get_battery {}` | `(what's \| what is) [my \| the] battery [level \| percentage \| at]` · `how much battery (do i have [left] \| is left)` · `battery [level \| percentage \| status]` · `check [my \| the] battery` · `how's [my \| the] battery` |
| Play | `media_control {action: play}` | `play` · `resume` · `unpause` · `(play \| resume) [the \| my] music` · `resume playback` |
| Pause | `media_control {action: pause}` | `pause` · `pause [the \| my] (music \| song \| podcast \| video \| playback)` |
| Stop | `media_control {action: stop}` | `stop [the \| my] (music \| playback)` (a bare "stop" declines: it may mean a ringing alarm or Sotto's own voice) |
| Next | `media_control {action: next}` | `next` · `skip` · `(next \| skip) (song \| track)` · `skip (this \| the) (song \| track)` · `[play] the next (song \| track)` |
| Previous | `media_control {action: previous}` | `previous [song \| track]` · `[play] the previous (song \| track)` · `go back a (song \| track)` |
| The time | none (the phone clock) | `what time is it [now \| right now]` · `(what's \| what is) the time [now \| right now]` · `tell me the time` |

**Slots.**

- `{count}` is a number word from `one` to `ninety nine` ("twenty five" is two words) or the digits 1 to 99, never
  `zero`. `a` or `an` counts as one only directly before a singular unit.
- `{unit}` is `second`, `minute`, or `hour`, singular or plural (agreement is not enforced, so a misheard plural
  ending does not cost a match).
- `{duration}` is one of: `{count} {unit}`; `(a | an | one) (minute | hour) and a half`; `{count} and a half
  (minutes | hours)`; `half (an hour | a minute)`; `{count} (hour | hours) [and] {count} (minute | minutes)`;
  `{count} (minute | minutes) [and] {count} (second | seconds)`. Hours run 1 to 24, minutes and seconds 1 to 99,
  and the total must fall in 1 s to 86,400 s, the range Android's `AlarmClock.EXTRA_LENGTH` accepts.
- `{clock}` is one of: `{h} [o'clock] [{meridiem}]` with h 1 to 12; `{h} {mm} [{meridiem}]` where `{mm}` is
  `oh` plus one to nine, or ten to fifty nine ("seven fifteen", "seven oh five"; "seven five" declines); `(half |
  quarter) past {h} [{meridiem}]` and `quarter to {h} [{meridiem}]`; a 24-hour `{H} [{mm}]` with H 13 to 23 and no
  meridiem; `noon`; `midnight`.
- `{meridiem}` is `am`, `a m`, `pm`, `p m`, `in the morning` (AM), `in the afternoon` (12 and 1 to 6, PM), `in the
  evening` (5 to 11, PM), or `at night` (6 to 11 PM, and 12 as midnight). A meridiem phrase outside its hours
  declines.
- With no meridiem, h 1 to 12 resolves to whichever of the two clock times comes next (My call, below). The reply
  always says AM or PM, so the owner hears which.

**Running it.** A match runs only if all of these hold, checked in this order:

1. The phone is paired, no turn is streaming, and no opened chat is loading (`canSend`'s state checks, minus
   the link check).
2. The conversation's `ChatBinding` names no project, or names the default project (the phone knows which
   project is the default from `ProjectInfo.isDefault`, `chat/ChatOrganizer.kt`). A binding to any other project
   declines, whether it names a chat or only the project (`chatId` null, "New chat in this project"): a project
   can turn a phone tool off, and the phone matcher stays out of projects altogether (My call).
3. For a tool intent: the tool is enabled in `ToolPolicyStore`, its stored `confirm` is not `always`, its
   capability is granted in the live `CapabilityProbe` snapshot, and it is not in
   `ToolInvocationHandler.LOCALLY_HIGH_RISK_TOOLS`. These are the same checks `ToolInvocationHandler.precheck`
   makes for a `tool.invoke`, through the same `ToolAvailability` from `ToolLoop`.
4. The phone also honors the `tool_toggle` records its `SyncMirror` already holds (sync.md 7.4). If any record it
   can see for the tool, at global scope or at the scope of the conversation's resolved project (the default
   project's own rows included), is off or carries `confirm: always`, the fast path declines (My call). This
   closes the default project's project-scope rows, which `ToolPolicyStore` does not apply, so the anti-goal on
   `confirm: always` holds for every scope the phone can see. Chat scope has no wire and stays the one gap.
5. The tool's executor answers `prepare` with `Ready`.

Any check that fails before the action runs declines silently, and the utterance goes to the Mac as an ordinary
turn (so a tool the owner never enabled gets the model's usual "turn it on in the Sotto app" answer). The action
runs through `ToolLoop`'s existing `AlertingToolExecutor` over the `DeviceToolExecutorRegistry`
(`app/.../tools/ToolLoop.kt`): the same executor instances a Mac `tool.invoke` uses. There is no second device
path. `ToolLoop` exposes one small runner for this that reuses the handler's precheck and its execute guard, so
the two cannot drift. Once the action has been attempted, the utterance never goes to the Mac as well: a failed
or unavailable result is answered from the failure template, so an action is never attempted twice.

### 2. Recording a fast-path exchange on the Mac

Today a chat on the Mac holds user and assistant text only (`main._persist_user_message` and
`_persist_assistant_message`), and the phone resends its whole visible transcript as `messages` on every turn.
So a phone-handled exchange left unreported would still reach the model as history on the next Mac turn, but
would be missing from the chat as the Mac app and the drawer show it, and from the audit trail. That is the gap
the edge model already leaves ("the edge reply itself is never stored there"); the fast path should not widen it.

**The record.** A fast-path exchange becomes one record, sent after the reply is spoken:

```json
{
  "turn_id": "0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40",
  "occurred_at": 1762450123.4,
  "user": "Set a timer for five minutes.",
  "assistant": "Timer set for five minutes.",
  "tool": {"name": "set_timer", "status": "ok", "arguments": {"duration_seconds": 300}, "error_code": null}
}
```

`user` is the punctuated `finalText` the transcript shows. `tool` is null for the time. `turn_id` is the id the
voice loop already mints per spoken turn (`VoiceTurnTracker.begin`). In the phone's outbox each record also keeps
a local conversation key and the binding it is to be sent with (chat id, project id, wake origin); those travel as
the request's headers, not in the body.

**One route, one record at a time.** Records reach the Mac only through `POST /v1/local-turns`, which carries one
record. It takes the same `X-Sotto-Chat-Id`, `X-Sotto-Project-Id`, and `X-Sotto-Origin` headers as a completion
(api.md 7.3 and 7.8), resolves or creates the chat by the same rules, and echoes the ids. Its `2xx` is the
acknowledgment: `201` for a record it stored, `200` for one it already holds. Completions carry no records (My
call). The outbox sends its records oldest first, one at a time, on its own coroutine. It never runs ahead of a
completion and a completion never waits for it: the two may be in flight at once, and the timestamps below keep
the chat in order regardless. The outbox flushes right after a fast-path reply, when the link comes back
(`LinkStatusSource` reports online), and after each Mac turn completes.

**Answers (My call).**

| Answer | What the outbox does |
| --- | --- |
| `200` or `201` | Removes the record and continues. |
| `404` with code `chat_not_found` or `project_not_found` | Drops the record (its chat or project is gone, as for a completion) and continues. |
| Any other `404`, or `405` | The Mac predates the route. Keeps the record and stops flushing until the next pairing or app update. |
| `422` | Drops the record with a logged warning, since it can never succeed, and continues. |
| `503`, any other status, or a transport failure | Keeps the record and stops until the next trigger. |

The Mac's insert is unique on (verified peer, `turn_id`), so a retry after a lost acknowledgment stores nothing
twice, even when two sends of one record race.

**One conversation, one chat (My call).** Records with the same conversation key are sent in order. When a
response echoes a chat id, the outbox writes that id (and its project id) into the key's records still queued
before it sends them, so two commands in one offline wake session land in one hidden chat even after the overlay
session has ended. The same happens when a completion of that conversation binds it to a chat: the view model
reports its new binding to the outbox, so records still queued follow the chat the Mac turn created. A key names
one conversation's chat: New chat, opening a drawer chat, or deleting the open chat starts a new key, so earlier
records stay with the chat they belong to. One race is accepted: an unbound record already in flight while a
completion of the same conversation creates its chat can create a second chat. It needs a follow-up spoken within
one round trip of the reply, which the time the reply takes to speak rules out in practice.

**Time and order on the Mac (My call).** The record's two messages are stored at the phone's `occurred_at`
(the assistant message 1 ms after the user message), clamped to no later than receipt and no earlier than 7 days
before it, so `ChatStore.append_message` takes an optional caller-supplied `created_at`. The chat's
`last_activity_at` moves to the later of its current value and `occurred_at`. Messages already list in
`created_at` order (data-and-rest.md 4.7), so a record flushed late sorts among Mac turns by when it happened.
The record is not counted in `user_turns` and never promotes a hidden chat (section 5).

**The audit row.** When `SOTTO_AUDIT_RETENTION` keeps a trail, a record with a tool writes one `tool_invocations`
row: the tool, `risk` from the registry, `executor` `phone`, the phone's status and error code,
`requires_confirmation` false, `decision` null, the chat, `turn_id`, the verified `peer_id`, and `created_at` set
to the same clamped `occurred_at`. Argument values follow the existing rule (stored only under
`SOTTO_AUDIT_DEBUG`). A new column `source` says `mac` for a call the orchestrator dispatched and `phone` for one
the phone reports, because the trail's promise is that the orchestrator is the one place that dispatches
(tools.md section 7), and a phone-reported row is a different kind of evidence. The Mac validates a record before
writing anything: the tool must be one of the five, the status one of the five terminal statuses, the arguments
valid against the tool's schema, and the texts non-empty and capped, or it answers `422`. When its own policy
resolution for that chat disagrees (a chat-scope "off" the phone could not see), it still stores the record,
since the action happened, and logs a warning.

**Offline.** The outbox is persisted and process-wide (like `ToolLoop`), so a wake overlay session that ends
does not lose its records. It holds at most 200, the oldest dropped and counted in the log. Unpairing and "Erase
everything" empty it, so a record never reaches a Mac other than the one the phone was paired with when it
happened.

### 3. Template replies on the Mac

**When.** Inside `run_agent_turn`'s dispatch loop (`server/orchestrator/src/orchestrator/agent.py`), after the
calls of a step are dispatched, the loop ends the turn with a template reply instead of a second model step only
when every one of these holds:

1. It is the turn's first model step.
2. The step streamed no text (a step that already said something gets the normal second pass).
3. The step emitted exactly one call, to `set_timer`, `set_alarm`, `get_battery`, `toggle_flashlight`, or
   `media_control`.
4. The resolved spec is `low` risk and `requires_confirmation` resolved false. A `high` tool, or any tool a scope
   has escalated to `always`, never takes this path.
5. The result is `ok` after `_enforce_consent`. Any other status gets the second pass so the model can explain.
6. The latest user message (the raw history text, without the turn note) passes the shared screen of section 4
   (normalize, strip one polite prefix and suffix, at most 14 words, veto list), without the grammar (My call).
   This is the guard against "set a timer for ten minutes and then tell me what to
   cook", where the model calls `set_timer` first and means to keep going.

Otherwise nothing changes. The template is rendered from the tool's own `ok` output (`duration_seconds`, `time`,
`level_percent` and `charging`, `on`, `action`; see the executors in `app/.../tools/`), yielded as one
`AssistantTextDelta`, appended as the assistant message, and the turn completes with `stop`. `_dispatch_call`
returns its `ToolResult` alongside the tool message so the loop can see the status. Audit, titling, and memory
capture run exactly as for any turn.

**Prompt cache.** The template text enters only the assistant message, which the phone resends as history on the
next turn like any reply; nothing enters the system message, and no instruction about templates is added to the
persona. Each such turn sends the model one request instead of two, which also spends one fewer of the runner's
few prompt snapshots (agent-loop.md 7.3 and 7.5).

**Typed turns** take this path too (My call): the reply reads fine on screen, and the step-6 guard does not depend
on how the words arrived.

### 4. One screen and one reply vocabulary for both sides

**The shared screen.** Defined once, here; the phone (step 1 of section 1) and the Mac (step 6 of section
3) each implement it, and both run the same test vector file: each vector is an input, whether it passes, and
either the remainder or the step and word that declined it.

| Step | Rule |
| --- | --- |
| 1. Normalize | Lowercase. Turn every character that is not a letter, a digit, or an apostrophe between two letters into a space ("7:30" becomes "7 30", "Pause." becomes "pause"). Split on whitespace. |
| 2. Strip | Remove at most one polite prefix from the start, the longest that matches: `can you please`, `could you please`, `please`, `can you`, `could you`, `would you`, `will you`. Then remove at most one polite suffix from the end: `thank you`, `for me`, `please`, `thanks`. |
| 3. Length | More than 14 words left declines. |
| 4. Veto | Any word left that is on the veto list (section 1) declines. The one exception is `and` when it is followed by `a half`, or sits between `hour`, `hours`, `minute`, or `minutes` and a count, so the two duration forms that name it pass. |

The phone goes on to the contact check and the grammar; the Mac stops here.

**Replies.**

| Intent | Reply | Example |
| --- | --- | --- |
| Timer | `Timer set for {duration}.` | "Timer set for one hour and thirty minutes." |
| Alarm | `Alarm set for {time}.` | "Alarm set for 7:30 AM." |
| Battery | `Battery is at {level} percent.`, or `... percent and charging.` | "Battery is at 64 percent and charging." |
| Flashlight | `Flashlight on.` / `Flashlight off.` | |
| Media | On the phone, an earcon and no speech (a failure gets the failure template). The text is still recorded in the chat, and the Mac's template path, which has no earcon, speaks it: `Playing.` / `Paused.` / `Stopped.` / `Next track.` / `Previous track.` | |
| The time (phone only) | `It's {time}.` | "It's 6:42 PM." |
| Attempted and failed (phone only) | `I couldn't {action}.` | "I couldn't set that timer." |

`{duration}` is rendered from seconds by one rule on both sides (hours, minutes, seconds, zeros left out, "and"
before the last part), so the phone and the Mac say the same words for the same timer. Grammar words, the veto
list, the templates, and the shared corpus live in one data file that both builds read, locked to both by
tests, following the `docs/specs/audio-contract.json` precedent.

### 5. How it meets the rest of the app

- **Wake overlay and in-app voice mode** both run `rememberVoiceLoop`, so both get the fast path with no
  surface-specific code. After a fast-path reply the loop rests and reopens the mic as after any reply.
- **The voice must be loaded.** `OnDeviceTts.speak` and `startStreaming` return silently while the Kokoro voice
  is still loading (`tts ?: return`), and the overlay builds its own `OnDeviceTts` when the session is created. A
  Mac reply rarely arrives that early; a fast-path reply will. The reply effect must wait for the voice (bounded
  at 3 s) instead of dropping the reply.
- **Typed turns** do not use the phone matcher (My call). Typed text has digits, punctuation, and typing habits
  the grammar and corpus are not built for, and typing is not where the 3.5 s hurts. The composer's dictation
  button fills the text field and sends as a typed turn, so it does not use it either.
- **Confirmation** is untouched. No covered tool is `high`, a stored `confirm: always` declines, and
  `send_sms`, `place_call`, and every Shizuku tool stay on the Mac with their spoken or carded confirmation
  (tools.md 3.4). "Text" and "call" are on the veto list, so the phone never even parses them.
- **Off-network.** The fast path runs before `FallbackChatCompletionsClient` is ever reached, so a covered
  request works with no link and no Gemma bundle. A request it declines takes the existing offline path (the
  edge model if installed, else the spoken refusal). A fast-path reply is not marked `servedOnDevice`: that label
  says a smaller model answered, and no model did.
- **Chat organization.** A record sent from the wake overlay carries `X-Sotto-Origin: wake`, so a command that
  starts a chat starts it hidden under the drawer's Voice commands row, titled by the stand-in rule (first six
  words). No model title call is made for it (My call). A fast-path record never promotes a hidden chat and is not
  counted in `user_turns` (My call), so "pause", "next", "next" in one wake session does not push a chat of media
  keys into Recents. A Mac turn in the same chat counts and promotes as today.

## My calls (not confirmed by the owner; flagged for review)

- The matcher reads the corrected raw transcript (a new `DictationState` field), not the punctuated `finalText`.
- Polite prefixes and suffixes are stripped ("can you", "please", "thanks"); "I want", "I'd like", fillers, and a
  leading "hey Sotto" echo are not, so those go to the Mac.
- "and" is allowed only inside two duration forms ("an hour and a half", "one hour and thirty minutes").
- An alarm time without AM or PM resolves to the next occurrence, and the reply always says AM or PM.
- No timer labels, no relative alarms ("in ten minutes"), no bare "stop", no "light" or "lights", no pronouns
  ("pause it" goes to the Mac).
- A contact-name word anywhere declines, even when it is also a grammar word (names of more than two words, and function words, do not count; see step 2).
- The fast path runs only on a paired phone, and only when the conversation's binding names no project or the
  default project; a binding to another project, with or without a chat, declines.
- The phone honors the `tool_toggle` records in its sync mirror at global scope and at the conversation's project
  scope (the default project's own rows included): off or `confirm: always` declines.
- An action that was attempted and failed is answered on the phone from a failure template and never retried on
  the Mac.
- Records reach the Mac only through a new `POST /v1/local-turns`, one at a time and oldest first, never ahead of
  or blocking a completion; the route's `2xx` is the acknowledgment, and its insert is unique on (peer, `turn_id`).
- A `404` naming a gone chat or project drops a record; any other `404` or a `405` (a Mac without the route)
  keeps it and stops flushing until the next pairing or app update; a `422` drops it with a logged warning.
- Each record keeps a local conversation key. A chat id echoed for that key, or bound by a completion of that
  conversation, is written into the key's queued records, and New chat or opening another chat starts a new key.
- An unbound record in flight while a completion of the same conversation creates its chat can create a second
  chat; this race is accepted.
- A late record's messages are stored at the phone's `occurred_at`, clamped to no later than receipt and no
  earlier than 7 days before it; `last_activity_at` moves to the later of its value and `occurred_at`.
- The audit trail gains a `source` column (`mac` or `phone`), and the row's time is the same clamped
  `occurred_at`.
- A chat-scope "off" for a phone tool (only scripts write chat-scope rows; no app does) is not seen by the
  fast path. The Mac stores the record anyway and logs a warning.
- The outbox holds at most 200 records and is emptied by unpairing and by "Erase everything".
- A fast-path record never promotes a hidden chat, is not counted in `user_turns`, and gets only the stand-in
  title.
- A fast-path reply carries no transcript label.
- Typed turns use the Mac's template replies but not the phone matcher.
- The Mac's template path needs exactly one call, a first step with no text, and a user message that passes the
  shared screen (normalize, strip, 14 words or fewer, veto list) without the grammar. The screen is defined once
  as a table, with one test vector file both platforms read.
- "Under 1 s" is measured from the final transcript, not from the end of speech, because the endpoint wait is
  paid by every path and is a non-goal here.
- A Settings toggle, Voice defaults then "Quick commands on this phone", on by default, turns the phone matcher
  off.

## Evaluation

**Near-miss gate (zero false matches).** A corpus in the shared data file, run by unit tests on both platforms:

- At least 150 positives with the expected intent and arguments, and at least 300 near misses that must
  decline, spread over: negations ("don't set a timer for five minutes", "no, set it for ten"); questions about
  the action ("how long is a five minute timer", "should I set an alarm for seven", "did you turn the
  flashlight off", "is my battery low"); extra clauses and conjunctions ("set a timer for five minutes and turn
  on the flashlight", "pause the music then tell me a joke", "set an alarm for seven if it's a weekday");
  self-corrections ("set a timer for five actually ten minutes"); hedges ("set a timer for like five minutes");
  other places and times ("what time is it in Tokyo", "set an alarm for seven tomorrow"); contact names ("text
  Mom", "call Dad at seven", "tell Will the time", "set a timer for Mom"); chatter that starts with a command word
  ("next track was terrible", "play me something sad", "pause for a second and tell me a joke"); out-of-range
  slots ("set a timer for zero minutes", "set a timer for twenty five hours").
- A held-out set of at least 100 near misses written by someone who never saw the grammar (a subagent, as with
  the eval's tuning separation), kept apart and run as the acceptance gate.
- The Mac's step-6 guard runs on the same corpus: every near miss with an extra clause must fail it.
- One false match in either set fails the gate. A positive that declines is a coverage note, not a failure.

**Audio-level check (`test:hardware`).** The hotwords bias the recognizer toward `SET A TIMER` and `SET AN
ALARM` (audio.md section 11), which can also pull a near miss toward a command. Synthesize the near-miss corpus
in several voices, as #450 did with its 462 clips, run it through the real recognizer with the phone's hotwords,
then through the matcher: zero false matches, and record the positives' match rate (a target of 80% or more).

**Mac template path (`test:ci`).** Fake-model tests in `tests/test_agent.py` style: one covered call, `ok`, no
text, plain request gives the template and exactly one model request; any of text, a second call, a non-`ok`
status, a `high` tool, a `confirm: always` override, or a vetoed user message gives the second pass. The eval's
`multi_step` dimension runs the real loop, so it measures this path too; its scores, `no_premature_success`
included, must not drop.

**Latency targets.**

| Measure | Target | Tier |
| --- | --- | --- |
| Matcher time per utterance on the Pixel | p99 5 ms or less | `test:hardware` (a JVM benchmark in CI as a guard) |
| Extra time before a non-matching utterance's request leaves the phone | p99 10 ms or less | `test:hardware` |
| Final transcript to device action started | p95 150 ms or less | `test:hardware` |
| Final transcript to first reply audio, voice loaded | p50 500 ms or less, p95 1,000 ms or less | `test:hardware` |
| Mac: `tool.result` received to the reply's first content chunk on the template path | 50 ms or less | `test:hardware` |
| End-of-speech to first audio, for a covered request routed to the Mac | record before and after; the second model pass should disappear from it | `test:hardware` |

## Constraints

- **Prompt cache (#452).** No change to the system message. The template reply is an ordinary assistant
  message. A fast-path user message that first reaches the Mac inside a follow-up's history gets its turn note
  from the memo like any earlier message it has not seen (`turn_notes.TurnNoteMemo`).
- **Tool policy and consent.** The phone's `ToolPolicyStore` and `CapabilityProbe` are its hard local veto today
  and stay so; the fast path adds no way to run a tool the owner switched off. The Mac stays the authority for
  every turn that reaches it.
- **Audit retention is off by default** (tools.md 7.4). The fast path keeps that: no trail is kept unless the
  owner chose one.
- **Privacy.** No audio leaves the phone, as today. A record carries the words the owner said and the reply,
  which a Mac turn would have carried anyway. The contact book is read on the phone only, as today.
- **Encryption at rest.** Records are stored through the existing message and audit stores, so they are sealed
  under `SOTTO_STORE_ENCRYPTION` like any message. A locked Mac answers `503` `orchestrator_locked` and the
  outbox waits.
- **Specs to update with the change:** tools.md (phone-reported invocations, the `source` column, the fast-path
  preconditions), api.md (`POST /v1/local-turns` and its answers), data-and-rest.md (records do not count in
  `user_turns`; `append_message` with a caller-supplied `created_at`), agent-loop.md section 8 (the template step), audio.md section 11 (the raw transcript field),
  latency-budgets.md (the new rows), and testing.md (the corpus gate).

## Left to the builder

- The data file's format and location, and how the app build copies it into assets.
- The matcher's implementation: a small hand-written parser or a compiled template table, as long as it is pure,
  whole-sentence, and has no wildcards.
- The number-word parser, and how the time and alarm replies are rendered so Kokoro reads them correctly
  ("7:30 AM" or "seven thirty a m"); check on the device.
- The outbox's storage, the conversation key's form, and the idempotency table's shape and pruning on the Mac.
- How the voice loop and the view model share the fast-path check and `refusedSpokenTurn` (the loop asks
  `refusedSpokenTurn` before it sends today).
- Whether the Mac's template path has a config switch for evaluation runs.
- Whether a fast-path user message's turn note should carry its own `occurred_at` time (by seeding the memo when
  the record lands) rather than the time of the follow-up that first carries it.
- How the Mac app shows a phone-reported audit row.
