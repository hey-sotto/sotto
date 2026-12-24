# sotto Tool-Calling and Permission Contract

> Status: living contract. This document is the authoritative wire and data
> contract for tool calling and the permission model. It will change as the
> system evolves. When code and this document disagree, fix one of them in the
> same pull request. Two independent agents implementing the Mac side and the
> phone side from this document should produce compatible code.

## 0. Scope and reading order

This spec covers six things:

1. The canonical tool JSON schema (OpenAI function-calling shape, plus the sotto
   descriptor it is derived from).
2. The two-tier exposure format (enabled tools as callable function schemas vs
   disabled tools injected as visible-only name and one-line description).
3. The per-use confirmation request and response wire protocol between the Mac
   and the phone for high-risk tools.
4. The enablement authority and precedence (phone DataStore vs Mac canonical
   store), with a single source of truth and the justification for it.
5. The risk-tier enum and its default confirmation policy.
6. The v1 toolset list.

It references the design at `docs/index.html`, section 12 (Tools and the
permission model, FIG 6) and section 13 (Chats, projects and memory, FIG 7).
The OpenAI function-calling and streaming shapes used here were confirmed
against the current OpenAI chat completions specification (see Appendix C).

### Architecture context (do not contradict)

These are locked decisions from the design. Implementations honor them:

- **Transport** is **iroh**: peer-to-peer QUIC, dialed by public key, with a
  self-hostable relay as fallback. Not Tailscale, not Mullvad, not a system VPN.
- **iroh binding** is a small **Rust sidecar daemon** exposing a local socket.
  The Python orchestrator, the Kotlin app, and the Swift Mac app all talk to
  their local sidecar. There is one Rust implementation, not per-language FFI.
  All tool and confirmation messages in this document travel over the sidecar,
  not over a separate HTTP port.
- **Auth** is an **iroh peer public-key allowlist on the Mac**. There are no
  bearer tokens. App-layer authorization is the verified peer identity attached
  to every inbound frame. Tool dispatch, confirmation, and policy writes are
  authorized by peer NodeId, not by a token.
- **Store**: SQLite is the default and native store behind the existing
  `ChatStore` interface (`server/orchestrator/src/orchestrator/store.py`).
  Postgres is the container variant. Migrations use Alembic. The tool policy
  tables defined here live behind the same store contract and must pass the same
  shared contract test for both the SQLite and Postgres implementations.
- **Model tags** (Gemma 4, Parakeet) are not yet verified as real
  pullable tags. Treat model acquisition and verification as a human task. This
  contract does not depend on a specific tag.

### Role split

| Component | Language | Responsibility in this contract |
| --- | --- | --- |
| Orchestrator | Python (`server/orchestrator`) | Owns the canonical tool registry, the canonical enablement policy, prompt composition (two-tier exposure), the agent loop, and dispatch of tool calls. Executes Mac-side tools itself. |
| Mac sidecar | Rust | Bridges the orchestrator's local socket to iroh. Tags inbound frames with the verified peer NodeId. |
| Phone sidecar | Rust | Bridges the Kotlin app's local socket to iroh. Same binary as the Mac sidecar. |
| sotto app | Kotlin + Compose | Owns the tool executor for phone-side tools, the confirmation UI, OS permission and Shizuku grants, the settings UI, and the DataStore cache of policy. |

The orchestrator runs the model and emits tool calls. Phone-side tools execute
on the phone and round-trip their result back. Mac-side tools (web search,
knowledge or RAG) execute in the orchestrator and never leave the Mac.

---

## 1. Canonical tool schema

### 1.1 The sotto tool descriptor (source of truth)

Every tool is defined once, in the orchestrator, as a **sotto tool descriptor**.
The OpenAI function schema and the disabled-tool catalog entry are both derived
from it. Two implementations must agree on this descriptor, so it is specified
field by field.

```json
{
  "name": "send_sms",
  "display_name": "Send SMS",
  "description": "Send a text message to a phone number or known contact.",
  "risk": "high",
  "executor": "phone",
  "backed_by": "android.permission.SEND_SMS",
  "capability": "sms",
  "parameters": {
    "type": "object",
    "properties": {
      "to": {
        "type": "string",
        "description": "Recipient: a phone number in E.164 form, a contact name, or a choice label from an earlier ambiguous answer, for example \"Mom (mobile)\" or \"Mom (mobile, #2)\"."
      },
      "body": {
        "type": "string",
        "description": "Message text. Plain text only."
      }
    },
    "required": ["to", "body"],
    "additionalProperties": false
  }
}
```

Field contract:

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `name` | string | yes | Stable machine id. Snake_case, `^[a-z][a-z0-9_]{0,63}$`. This is the function name the model calls. Never reused for a different tool. |
| `display_name` | string | yes | Human label for the app UI and the disabled-tool catalog. |
| `description` | string | yes | One sentence, imperative, no markdown. Used verbatim both as the OpenAI `function.description` and as the disabled-tool blurb. Keep under 140 characters. |
| `risk` | enum | yes | One of `low`, `medium`, `high`. See section 5. |
| `executor` | enum | yes | `phone` or `mac`. Decides whether a call round-trips to the phone or runs in the orchestrator. |
| `backed_by` | string | yes | The concrete OS permission, Shizuku capability, or `server` for Mac-side tools. Documentation and audit only. |
| `capability` | string | yes for `executor: phone` | Stable capability key the phone reports as granted or not granted (section 4.3). `null` for Mac-side tools. |
| `parameters` | JSON Schema (draft 2020-12 subset) | yes | The argument schema. Must be `type: object` with `additionalProperties: false`. Empty params are `{"type":"object","properties":{},"additionalProperties":false}`. |
| `available` | bool | no, defaults `true` | Whether the orchestrator build can actually execute the tool. `false` marks a Mac-side tool this spec declares but nothing implements yet; it is withheld from every surface (section 6.3). Deployment state, never sent to the model. |

Descriptor JSON for v1 lives in the orchestrator and is the single registry.
The phone does not define its own tool schemas. It receives the active set from
the Mac (section 4) and only needs to know how to *execute* each `name` it
supports.

### 1.2 Activity display functions

Each tool may supply a display function in `tools.py` (`TOOL_DISPLAY`, keyed by tool name) that
builds the text of its activity item: `ToolLabels(label, summary, detail)`. It is called with the
`ToolCall` and a `ToolResult`, or `None` while the call is running. `display_for` is the only
entry point. It falls back to a generic label (`Used \`tool_name\``, `Using \`tool_name\`` while
running) for a tool with no function or a function that raises, and always clamps the label to 80
characters, the summary to 80 and the detail to 4000. Labels are plain text: present tense while
running, past tense once `ok`, and, for any other outcome, `Couldn't` plus the lowercased imperative (`Couldn't send a text to
Mum`), or `Didn't` plus it (`Didn't send a text to Mum`) when the user declined. The generic label
reads `Couldn't use \`tool_name\`` or `Didn't use \`tool_name\``. The summary carries the reason:
`Declined`, `Failed`, `Timed out` or `Not available`. Display functions return the bare imperative;
`display_for` adds the prefix.
`item_state_for` maps `ok` to `done`, a `denied` result whose `decision` is `denied` to `skipped`,
and every other status to `failed`.

Privacy rules for phone tools (`executor: phone`):

- A display function reads `ToolResult.status` and the Mac's own `call.arguments` only. It never
  reads `result.output`, so nothing the phone resolved locally (a number, a contact card) can
  reach a label, summary or detail.
- `send_sms` and `place_call` name the recipient only when the argument has no run of 3 or more
  digits (`recipient_phrase`), otherwise they say `a contact`. Other echoed arguments (app name,
  destination, alarm time, event title) use the same digit rule and fall back to a generic noun.
- Free text bodies (SMS body, clipboard text, shared content, timer labels) are never echoed.

Only Mac tools may read their own output: `web_search` reads its `results` for a count summary
(`5 results`) and a detail of titles and URLs, one pair per result.

### 1.3 Derived OpenAI function schema (enabled tools)

For each **enabled** tool, the orchestrator emits a standard OpenAI
function-calling tool object into the `tools` array of the model request:

```json
{
  "type": "function",
  "function": {
    "name": "send_sms",
    "description": "Send a text message to a phone number or known contact.",
    "parameters": {
      "type": "object",
      "properties": {
        "to":   { "type": "string", "description": "Recipient: a phone number in E.164 form, a contact name, or a choice label from an earlier ambiguous answer, for example \"Mom (mobile)\" or \"Mom (mobile, #2)\"." },
        "body": { "type": "string", "description": "Message text. Plain text only." }
      },
      "required": ["to", "body"],
      "additionalProperties": false
    }
  }
}
```

This is the canonical recommended shape. It is exactly the OpenAI chat
completions tool shape, so any OpenAI-compatible serving backend (Ollama, MLX
with an OpenAI-compatible front, or a direct OpenAI client) accepts it
unchanged. The orchestrator already exposes an OpenAI-compatible surface, so
this keeps one schema across the model boundary and the client boundary.

The model's reply, when it decides to act, is the standard assistant message
with `tool_calls`:

```json
{
  "role": "assistant",
  "content": null,
  "tool_calls": [
    {
      "id": "call_abc123",
      "type": "function",
      "function": { "name": "send_sms", "arguments": "{\"to\":\"+14155550123\",\"body\":\"running 10 late\"}" }
    }
  ]
}
```

`arguments` is a JSON **string** that the orchestrator parses and validates
against the descriptor `parameters` before dispatch. A call whose arguments fail
schema validation is never dispatched. The orchestrator returns a tool message
with an error result (section 3.6) so the model can correct itself.

---

## 2. Two-tier exposure

The model is aware of every tool by name, but only enabled tools are callable.
This is FIG 6 in the design.

### 2.1 Tier one: enabled tools as callable function schemas

Enabled tools are serialized into the request `tools` array as full OpenAI
function schemas (section 1.3). "Enabled" is resolved per turn as:

```
callable(tool) = policy_enabled(tool, chat) AND capability_available(tool)
```

- `policy_enabled` comes from the canonical policy store with project and chat
  precedence (section 4).
- `capability_available` is true for all `executor: mac` tools, and for
  `executor: phone` tools is true only when the phone has reported the matching
  `capability` as granted, or as requestable, in its most recent capability handshake
  (section 4.3).

A tool that is policy-enabled but whose OS permission the phone has not granted
is **not** callable. It appears in tier two instead, so the model can tell the
user to finish granting it. A capability the phone lists as `requestable`
(section 4.3) is the exception: its tool stays callable, and the phone asks for the
permission at the point of use.

The Mac applies `capability_available` once, when the turn starts, from the cached
`caps.report` of the phone that drove the turn (its verified peer id; a turn with
no peer id uses the only attached phone, and with none or several attached it
applies no capability gate). A phone that has never reported is not gated:
exposure is policy-only until its first report, and the dispatch-time check
(Appendix B) refuses an ungranted call. A phone that reconnects keeps its last
report for this gate until it reports again, so the prompt stays the one already
cached. The Mac also stores each changed report (capability keys and the Shizuku
flag only, sealed under store encryption) and reads it back at startup and after an
unlock, so a restarted Mac warms the same tool block the phone's first turn will
render. With no phone attached and exactly one remembered, a peerless prompt (the
anchor and keep-warm jobs) uses that phone's report. A restored report is a prompt
view only: it grants no call, and the dispatch-time check still waits for the
phone's own report. A report that arrives mid-turn does not
change the running turn. `GET /v1/tools/policy/effective` stays policy-only.

### 2.2 Tier two: disabled tools as visible-only catalog

Every tool that is not callable is injected into the system prompt as a
visible-only catalog: `display_name` and the one-line `description` only. No
parameters, no schema. The model can name it and point the user to the app, but
cannot invoke it.

Recommended catalog block, appended to the system prompt:

```
# Tools you can SEE but CANNOT use right now
# The user must enable these in the sotto app (Tools screen). Do not attempt to call them.
- Send SMS: Send a text message to a phone number or known contact.
- Place a call: Start a phone call to a number or known contact.
- Toggle a system setting: Change a device setting such as Wi-Fi or Bluetooth.
```

The format is intentionally a comment-style plain list, not JSON, so the model
does not mistake it for a callable schema. When asked for a disabled capability,
the model should respond in the spirit of the design example: "I do not have
access to Send SMS right now. You can enable it in the sotto app's Tools
screen." A tool that is policy-enabled but blocked only by a missing OS
permission is not listed there. The orchestrator lists it in its own block,
`## Tools that need a permission on the phone`, with each line annotated
`(permission needed; ask the user to grant it on the phone)`, so the model
phrases it as "you still need to grant the SMS permission" and never calls the
tool "off".

### 2.3 Ordering and determinism

Both tiers are sorted by `name` ascending so prompt composition is
deterministic and cache-friendly. The two-tier split partitions the full
registry: every registered tool appears in exactly one tier on every turn.

When tool dispatch is off (`SOTTO_TOOLS_ENABLED` unset, so the orchestrator has no
dispatcher to run a call), nothing can execute, so every exposed tool is placed in
tier two whatever the policy says. The model is never handed a callable schema whose
call the loop would drop.

---

## 3. Per-use confirmation wire protocol (Mac to phone)

High-risk tool calls require explicit human approval on the phone before they
execute. This section is the exact message contract. Both sides must implement
it identically.

### 3.1 Channel and framing

Tool and confirmation messages travel over a dedicated **app-control stream**
the sidecar carries to the paired peer on its own ALPN (`sotto/ctrl/1`), distinct
from the opaque HTTP data plane (`sotto/data/1`) so tool control never shares a
stream with chat or audio traffic. Every inbound app-control connection is gated
by the same NodeId allowlist as the data plane, before any frame flows. Framing
is **length-prefixed JSON**:

```
[4-byte big-endian uint32 length N][N bytes of UTF-8 JSON]
```

Length prefixing (not newline-delimited JSON) is required because tool
arguments and results can contain newlines. One frame is exactly one message
object. Maximum frame length is 1 MiB; a larger payload is an error.

Every inbound frame the orchestrator receives carries the verified iroh peer
NodeId, supplied by the Mac sidecar out of band (not inside the JSON). The
orchestrator rejects any frame whose NodeId is not on the Mac's allowlist. There
is no token field in the messages; peer identity is the authorization.

The orchestrator takes these streams eagerly. Its control channel
(`SidecarControlChannel`, started in the lifespan when tool dispatch and a
sidecar socket are both configured) keeps one `control.attach` pending at all
times and attaches again as soon as one returns, so a phone's stream is taken,
and its opening `caps.report` (section 4.3) cached and audited, when the phone
connects rather than on the first tool call. A failed attach (the sidecar absent,
restarting, or not answering) is retried with a capped backoff (0.5 s doubling to
30 s), the same shape as the sync acceptor's. The channel holds the newest stream
per peer: a stream from a peer that already has one replaces it, and the older
stream is closed, failing any invocation still waiting on it as `unavailable`, so
a dead stream left queued by an earlier connection never shadows a live one. A
`tool.invoke` goes to the phone that drove the turn (the turn's verified peer id,
`X-Sotto-Peer`): only that peer's stream, waiting up to 5 s for it before it
resolves `unavailable` (`phone_unreachable`). It never falls back to another
phone. A turn with no peer id (a Mac-originated chat) uses the stream only when
exactly one phone is attached; with several attached it resolves `unavailable`
(`phone_unreachable`), since nothing says which phone should act. The dispatch-time
capability backstop reads the targeted peer's `caps.report`. The wait is skipped,
and a waiting call ends at once, when the attach loop's latest attempt could not
reach the sidecar at all (the connection was refused or the socket file is
missing): no phone can attach then, so the call resolves `unavailable`
(`phone_unreachable`) immediately. Such a call
also wakes the attach loop to retry at once instead of sleeping out the rest of
its backoff, so a sidecar that has come back is noticed by the next call rather
than up to 30 s later. A sidecar that is up with no phone attached yet still gets
the full 5 s. An inbound frame only reaches the invocations that were
sent on its own stream, so one peer can never answer, approve, or cancel another
peer's call. Shutdown cancels the pending attach (closing its socket, so the
sidecar never hands the next stream to a consumer that left) and closes every
stream.

### 3.2 Message envelope

Every control message shares this envelope:

```json
{
  "type": "tool.invoke",
  "v": 1,
  "id": "msg_01HZ...",
  "turn_id": "turn_01HZ...",
  "ts": 1751130000.123
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `type` | string | Message type (table below). |
| `v` | int | Protocol version. Currently `1`. |
| `id` | string | Unique message id (ULID recommended). |
| `turn_id` | string | The agent turn this message belongs to. Lets either side cancel a whole turn on barge-in. |
| `ts` | number | Unix seconds, float. |

When the completion request carries `X-Sotto-Turn-Id` (api.md section 7.7), every
`tool.invoke` of that turn carries that id; otherwise each invocation gets a fresh
one. With the header, the same id is on any `turn.cancel` for the turn, streamed or
buffered. The phone sends the header on each voice turn and speaks a confirmation
request (section 3.4) only when the request's `turn_id` is one it sent by voice, so
a turn typed on one surface can never be approved by voice on another. The id is
correlation only: it changes no tool enablement, confirmation policy, or peer
check.

Control message types:

| `type` | Direction | Purpose |
| --- | --- | --- |
| `tool.invoke` | Mac to phone | Dispatch a phone-side tool call. |
| `tool.confirm_request` | phone to Mac | Phone is showing a confirmation card and is waiting on the human. |
| `tool.confirm_decision` | phone to Mac | The human approved or denied. Informational; the result still follows. |
| `tool.result` | phone to Mac | Terminal result for one `invocation_id`. |
| `turn.cancel` | either | Abandon a turn (barge-in, timeout, user cancel). |

### 3.3 `tool.invoke` (Mac to phone)

The orchestrator forwards the model's tool call. It computes
`requires_confirmation` from the canonical risk tier and the chat policy
(section 5) so the phone does not need to recompute policy, only honor it. The
phone must still refuse to execute anything not currently policy-enabled, as a
defense-in-depth check.

```json
{
  "type": "tool.invoke",
  "v": 1,
  "id": "msg_01HZA",
  "turn_id": "turn_01HZ",
  "ts": 1751130000.123,
  "invocation_id": "call_abc123",
  "tool": "send_sms",
  "arguments": { "to": "+14155550123", "body": "running 10 late" },
  "risk": "high",
  "requires_confirmation": true,
  "summary": "Send SMS to +1 415 555 0123: \"running 10 late\""
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `invocation_id` | string | Equals the model `tool_calls[].id`. Correlates the eventual `tool.result`. |
| `tool` | string | Tool `name`. |
| `arguments` | object | Already parsed and schema-validated by the orchestrator. The phone may assume it is valid against the descriptor. |
| `risk` | enum | The canonical risk tier. |
| `requires_confirmation` | bool | If true, the phone must obtain human approval before executing. |
| `summary` | string | Human-readable one-line summary for the confirmation card. Plain text, no markdown. |

### 3.4 `tool.confirm_request` (phone to Mac)

When `requires_confirmation` is true, the phone asks the human (out loud during a voice
session, otherwise on a confirmation card; see below) and emits this so the Mac knows the
turn is paused on a human, can narrate ("I need your OK to send that text"), and will not
treat the silence as a tool timeout.

```json
{
  "type": "tool.confirm_request",
  "v": 1,
  "id": "msg_01HZB",
  "turn_id": "turn_01HZ",
  "ts": 1751130000.456,
  "invocation_id": "call_abc123",
  "prompt": "Send this text to +1 415 555 0123?"
}
```

**Spoken confirmation (hands-free).** The phone asks the human in one of two ways, and the
wire is the same for both (this frame, then `tool.confirm_decision`):

- **Out loud, only for a spoken turn.** A voice surface (in-app voice mode or the wake
  overlay) registers a confirmer with the phone's confirmation controller while it is on
  screen, unmuted, and the phone is unlocked. A request is spoken instead of carded only when
  all of these hold when it arrives: the request's `turn_id` is one the surface minted for its
  own spoken send and that turn is still running, the surface is visible (its lifecycle at
  least started; the overlay's host is started only while shown), its mic is not muted, and the
  phone is not locked (`KeyguardManager.isDeviceLocked`). The same check runs again before each
  question is spoken (the read-back and the re-ask, so a phone that locked during the first
  listen hands the request to the card without saying the re-ask aloud), after it has played
  (before the mic opens), and once the answer is in (before a yes can count). A typed turn,
  another surface's turn, a finished turn, a backgrounded app, a muted mic, or a locked phone gets
  the card and its tray alert instead, and acting on that alert
  needs an unlock, so a spoken yes can never approve an action from a locked phone.
  **The turn id.** Every send mints a fresh id (a lowercase hyphenated UUID) and sends it
  as the `X-Sotto-Turn-Id` header on `POST /v1/chat/completions` (format `^[0-9A-Za-z-]{8,64}$`,
  anything else a `400 invalid_turn_id`); a typed send carries one too, and a Retry resends the id its turn used (`api.md` 7.7). The surface records the id
  before the request goes out and drops it when the turn ends (its reply completes or fails, a
  barge-in, a mode switch, or the surface going away). A Mac that honors the header stamps
  exactly that id as the `turn_id` of every `tool.invoke` (and any `turn.cancel`) of the turn,
  so the phone can tell its own turn's confirmations apart; several open surfaces each speak
  only their own turn's request. Spoken confirmation is live once the Mac honors the header; a
  Mac that ignores it stamps its own ids, which never match, so its requests go to the card.
  When spoken:
  1. Any capture already running is cancelled and its recorder awaited, before the question
     plays and again before the answer is listened for. A mic left hot (hands-free voice mode
     sitting in Listening) would otherwise record the phone's own question and return its tail
     as the answer.
  2. The phone speaks a **read-back** it builds itself from the tool, the resolved recipient,
     and the resolved arguments: `send_sms` reads "Text {who}: {body}. Send it, yes or no?",
     `place_call` reads "Call {who}, yes or no?", and any other confirming tool reads
     "{summary}. Go ahead, yes or no?". A tail such as "Send it?" or "Go ahead?" is a complete
     yes on its own and, over Bluetooth output latency, the last half second of the question
     could still be playing when the mic opens; ending every question on "no" makes every tail
     of it, from the last word to the whole text, classify as a no, never a yes. `{who}`
     is the contact label read naturally ("Mom's mobile") with the digits dropped, or the
     number spelled digit by digit when there is no label. The read-back carries the real
     name and number, so it is built and spoken on the phone and never sent to the Mac.
  3. It opens the mic only after the question has drained plus a 300 ms guard (half-duplex),
     plays the listening earcon the moment the mic is actually capturing, and listens up to 8 s.
     Nothing is trimmed from the start of the capture.
  4. A small pure matcher approves only a **plain yes**: every word of the answer must be a yes
     word (yes, yeah, yep, yup, sure, ok, okay, send, send it, do it, go ahead) or filler
     (please, just, it, that, them, sotto, um, uh), with at least one yes word. A negation or
     hesitation word anywhere (no, nope, not, cancel, stop, don't, do not, never mind, wait,
     hold, hold on, later, instead, maybe, unsure, don't know) denies. "Call" is never a yes
     word, since the read-back for a call says "Call Mom's mobile". Anything else ("sure, but
     change it", or an echo of the read-back) is unclear and is asked once more, naming the
     tool's action but asking for a yes the matcher accepts: "Sorry, say yes to send it, or
     cancel?", "Sorry, say yes to call, or cancel?", or "Sorry, say yes to go ahead, or
     cancel?". The answer is matched against the same words.
  5. A second unclear answer, 8 s of silence, a recognizer error, a voice that cannot speak,
     or the voice surface closing mid-question all **deny**. Muting the mic, the surface
     leaving the screen, or the screen going off (`ACTION_SCREEN_OFF`, watched only while a
     question is live) stops the voice and the mic and moves the request to the card, as does
     the phone locking during the listen. Nothing runs without a clear yes, and the whole exchange (at most two listens) ends
     well inside the 120 s budget (3.8).
  "Sent." or "Cancelled." is never spoken by the phone: it comes through the model's normal
  reply after the `tool.result`. The voice loop also reopens the mic once after any reply
  that ends in a question, in push-to-talk as well as hands-free (chiming when it does), so a
  follow-up such as "Mobile or home?" can be answered without a tap.
- **On a card otherwise.** The conversation screen hosts the card (in-app voice mode draws it
  over itself instead, so only one copy is ever composed), which names the recipient (with the
  number, which stays on the phone) and, for a text, the message, with Approve and Cancel. The
  waiting-confirmation notification opens the app onto it.

Both paths resolve the same pending entry in one controller, and the first decision wins: a
late tap after a spoken answer, or a spoken answer after a tap, is ignored.

### 3.5 `tool.confirm_decision` (phone to Mac)

Sent when the human decides. Informational and auditable. The binding result is
the following `tool.result`.

```json
{
  "type": "tool.confirm_decision",
  "v": 1,
  "id": "msg_01HZC",
  "turn_id": "turn_01HZ",
  "ts": 1751130004.001,
  "invocation_id": "call_abc123",
  "decision": "approved"
}
```

`decision` is `approved` or `denied`.

### 3.6 `tool.result` (phone to Mac)

Terminal message for an invocation. Exactly one is sent per `invocation_id`.

```json
{
  "type": "tool.result",
  "v": 1,
  "id": "msg_01HZD",
  "turn_id": "turn_01HZ",
  "ts": 1751130004.222,
  "invocation_id": "call_abc123",
  "status": "ok",
  "output": { "message_id": "sms_9931", "delivered": true },
  "error": null
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | enum | `ok`, `denied`, `error`, `unavailable`, `timeout`. |
| `output` | object or null | Tool output on `ok`. Serialized into the tool message returned to the model. |
| `error` | object or null | `{ "code": string, "message": string }` on a non-ok status. |

Status meanings:

- `ok`: executed successfully.
- `denied`: the human declined a confirmation.
- `unavailable`: the OS permission or Shizuku grant is missing, or the tool is
  not policy-enabled on the phone. The tool stays in the turn's declared tool
  block (the block is fixed for the turn so the prompt cache holds); the phone's
  refusal is fed back to the model as the call's result.
- `error`: execution failed (the `error` object explains).
- `timeout`: the phone gave up waiting (see 3.8).

The orchestrator converts any `tool.result` into an OpenAI `tool` role message
for the next model step:

```json
{ "role": "tool", "tool_call_id": "call_abc123", "content": "{\"message_id\":\"sms_9931\",\"delivered\":true}" }
```

Error codes the phone sets on `error.code` (the set is open; a client treats an unknown
code as a plain failure and reads `message`):

| Code | Status | Meaning |
| --- | --- | --- |
| `bad_arguments` | `error` | An argument is missing or malformed, or `to` names no contact ("I couldn't find \"Mom\" in your contacts."). The model can correct itself or say so. |
| `ambiguous` | `error` | `to` fits more than one number (two numbers on one contact, or two contacts). The message lists the choices by label only, exactly like `"Mom (mobile)", "Mom (home)"` (two labels that would read the same are numbered `"Mom (mobile, #1)", "Mom (mobile, #2)"`, by a stable sort on the number's digits), and never a phone number: the message is relayed off the phone, so any run of four or more digits (with spaces, dots, dashes, parentheses, or a plus between them) in a label or in any failure message is replaced with `[number]`, whether it came from a display name or from a platform exception that echoed a destination. The model asks the owner which one, then calls again with that label as written. With more than 5 matches the message says there are too many to list and to ask for a more specific name, naming nobody; one contact with more than 5 numbers gets "too many numbers to list, ask which kind" instead. Never guessed, and no confirmation is shown for it. |
| `permission_missing` | `error` | `to` is a name but the phone does not hold contacts access, so it cannot be looked up. A number still works. (The same code with status `unavailable` means the tool's own OS permission is missing.) For a capability the phone reported as `requestable` (section 4.3), the phone returns it with status `error` when the owner declines or cannot answer the permission prompt, with a relayable message; the tool is not off and stays callable. |
| `send_failed`, `call_failed`, `execution_failed` | `error` | The platform refused or the action threw; `message` says why. |
| `user_denied`, `confirmation_timeout` | `denied`, `timeout` | The owner declined, or no decision arrived in the 120 s window. |

For non-ok statuses the `content` is a compact JSON object such as
`{"status":"denied","message":"User declined to send the SMS."}` so the model
can recover gracefully.

### 3.7 `turn.cancel` (either direction)

Barge-in, user cancel, or orchestrator abort. The receiver abandons all
in-flight invocations for `turn_id`. After a cancel, a late `tool.result` for
that turn is ignored.

```json
{ "type": "turn.cancel", "v": 1, "id": "msg_01HZE", "turn_id": "turn_01HZ", "ts": 1751130005.0, "reason": "barge_in" }
```

`reason` is one of `barge_in`, `user_cancel`, `timeout`, `error`.

### 3.8 Timeouts

- A non-confirming tool: the orchestrator waits up to **30 s** for `tool.result`,
  then treats the invocation as `timeout` and sends `turn.cancel` for that
  invocation's turn if no other work is pending.
- A confirming tool: once `tool.confirm_request` is received, the human-wait
  clock is **120 s**. If the human does not decide, the phone emits a
  `tool.result` with `status: timeout` and dismisses the card.

### 3.9 Example transcript (high-risk, approved)

```
Mac  -> phone : tool.invoke        { invocation_id: call_abc123, tool: send_sms, requires_confirmation: true }
phone-> Mac   : tool.confirm_request { invocation_id: call_abc123, prompt: "Send this text to +1 415 555 0123?" }
(Mac narrates via TTS: "I need your OK to send that text.")
(user taps Approve)
phone-> Mac   : tool.confirm_decision { invocation_id: call_abc123, decision: approved }
phone-> Mac   : tool.result          { invocation_id: call_abc123, status: ok, output: { delivered: true } }
(Mac feeds tool result to model; model produces final spoken reply)
```

### 3.10 Example transcript (high-risk, denied)

```
Mac  -> phone : tool.invoke           { invocation_id: call_def456, tool: place_call, requires_confirmation: true }
phone-> Mac   : tool.confirm_request  { invocation_id: call_def456, prompt: "Call Mom now?" }
(user taps Deny)
phone-> Mac   : tool.confirm_decision { invocation_id: call_def456, decision: denied }
phone-> Mac   : tool.result           { invocation_id: call_def456, status: denied, error: { code: "user_denied", message: "User declined to place the call." } }
(model: "Okay, I will not place the call.")
```

---

## 4. Enablement authority and precedence

### 4.1 Recommendation: the Mac canonical store is the single source of truth

There are two candidate authorities: the phone DataStore (where the design notes
tool toggles live, section 11 of `docs/index.html`) and the Mac canonical store
(which the design names as the source of truth for chats, projects, and tool
overrides, section 13, FIG 7). **The canonical enablement policy lives in the
Mac store. The phone DataStore is a write-through cache, not an authority.**

Justification:

1. **The orchestrator decides callability at prompt-compose time.** The two-tier
   split (section 2) happens on the Mac, before the model runs. If the phone were
   the authority, every turn would need a round-trip to read policy before
   composing the prompt, adding latency to the hot path the design budgets
   tightly (section 05). With the Mac as authority, composition is local.
2. **Policy is per project and per chat**, and projects, chats, and their
   project-scope policy rows (the `tool_overrides` a project reports) already live canonically on the Mac (FIG 7). Splitting the
   authority would mean two systems own overlapping rows, which is exactly the
   last-write-wins reconciliation pain the design already accepts for
   conversations. Keeping policy with the rows it scopes avoids a second sync
   domain.
3. **Audit and safety.** The Mac is the trust anchor (it holds the iroh
   allowlist). A capability contract you author should be enforced where it
   cannot be bypassed by a compromised or buggy client. The phone still has a
   hard local veto (it will not execute a tool it believes is disabled or
   ungranted), so this is defense in depth, not blind trust.

The phone DataStore keeps a mirror so the Tools screen renders offline and edits
feel instant. Edits are optimistic locally and written through to the Mac, and a
global toggle edited on the Mac flows back into the mirror over the sync session,
each side settling on the newest edit (sync.md section 7.4).

### 4.2 Precedence within the canonical store

Enablement is resolved per chat by layering scopes, narrowest wins:

```
effective_enabled(tool, chat) =
    chat_override(tool, chat)              # if set, wins
    else project_override(tool, project)  # if chat belongs to a project and set
    else global_default(tool)             # account-wide default
    else false                            # off by default
```

- Everything is **off by default** (design section 12). A fresh install can talk
  and answer, nothing more.
- A project may enable a tool that the global default leaves off (the design's
  "Work project allows calendar and SMS while a default chat allows neither").
- A chat override beats its project. A `null` override means "inherit".

Stored as a `tool_policy` table behind the `ChatStore`-style contract:

| Column | Type | Notes |
| --- | --- | --- |
| `tool_name` | text | FK to the registry by `name`. |
| `scope` | text | `global`, `project`, or `chat`. |
| `scope_id` | text or null | Project id or chat id. Null for `global`. |
| `enabled` | bool | The toggle. |
| `confirm` | text or null | Per-scope confirmation override: `always`, `never`, or null to use the tier default (section 5). |
| `updated_at` | real | Unix seconds, for last-write-wins. |

Unique on `(tool_name, scope, scope_id)`. This table is part of the store and
**must pass the shared `ChatStore` contract test for both the SQLite and the
Postgres implementations**, with Alembic migrations for both. Sync of phone
edits back to this table is last-write-wins on `updated_at`, matching the
conversation sync model.

### 4.3 Capability handshake (phone to Mac)

Enablement (policy) and capability (the OS permission actually being granted)
are separate. The phone reports its granted capabilities so the Mac can apply
the `callable = policy_enabled AND capability_available` rule from section 2.1.

On connect, and whenever a grant changes, the phone sends a `caps.report` on the
control stream:

```json
{
  "type": "caps.report",
  "v": 1,
  "id": "msg_01HZF",
  "ts": 1751130000.0,
  "granted": ["sms", "calendar_read", "alarms", "clipboard_write"],
  "requestable": ["phone_call"],
  "shizuku": true
}
```

`granted` is the list of `capability` keys the phone currently holds at the OS
level. `requestable` is optional: the capability keys whose OS permission is not
granted but which the phone can ask for at the point of use (for example
`phone_call`, requested when a call is placed). `granted` stays truthful. An absent
or malformed `requestable` means empty, so an older phone behaves as before;
non-string entries are dropped, the Mac ignores any key it does not allow as requestable (today only `phone_call`, so `sms` can never be), and a key in both lists counts once. The Mac treats a
requestable capability as available for the two-tier split and for the dispatch-time
backstop, so the call round-trips and the phone asks the owner; the tool is not
marked `(permission needed)`. Once the owner grants it, the phone reports it in
`granted` and drops it from `requestable`, with no change in callability. `shizuku` indicates whether the Shizuku bridge is authorized (gates all
Shizuku-backed tools). The Mac caches this per peer for one connection (the report
is dropped when the peer's current control stream is lost, and kept when a
reconnect merely replaces the stream, whose successor reports again) and
recomputes the two-tier split on the next turn. Once a peer has reported, a tool that is policy-enabled
but not in `granted` falls to tier two with the `(permission needed)` annotation.
A peer that has not reported yet is treated as unknown, not as holding nothing:
its tools stay callable and the dispatch-time check is the backstop (the caps
race). The prompt's tool block changes whenever a report changes a grant, which
costs one cold prompt; the prompt-cache anchor and warm jobs use the sole attached
phone's report so they match a real turn from that phone, and the Mac anchors the
cache again whenever a report (or that phone's disconnect) changes which tools are
gated for the sole attached phone.

One reported key backs no tool of its own: `contacts` (`android.permission.READ_CONTACTS`).
It is requested together with `send_sms` and `place_call` and tells the Mac that a contact
name in `to` can be resolved on the phone (section 6.2). It is not part of
`callable = policy_enabled AND capability_available`: a number works without it.

A capability is reported only when the installed app can both hold the permission
and act on it: a key whose tools have no device-side executor in this build must
not be reported as granted, since this report is the phone's half of the same
promise the Mac keeps with `available` (section 6.3). Reporting it anyway makes
the tool callable and then answers `unavailable`, which is exactly what the
two-tier split exists to avoid.

Each `caps.report` the Mac receives is also appended to the `permission_grants`
audit trail (section 7.2), recording `granted` only (never `requestable`), so the sequence of granted-capability states is
auditable over time. The recording is best-effort: an audit-write fault is logged
and swallowed rather than tearing down the control stream, since the caps cache is
already updated and the turn's callability is unaffected.

### 4.4 Policy writes: `PUT /v1/tools/policy`

The phone owns the Tools-screen toggles in its DataStore mirror and writes each
edit as a `tool_toggle` change on `sotto/sync/1` (sync.md section 7.4), which the
Mac's change log reconciles last-write-wins on `updated_at` and projects onto the
canonical `tool_policy` store (section 4.1). The Mac's own switches (the mac-app,
scripts) are written with a peer-authenticated data-plane call:

```
PUT /v1/tools/policy
{ "tool_name": "send_sms", "scope": "global", "scope_id": null,
  "enabled": true, "confirm": null, "updated_at": 1751130000.0 }
```

The Mac validates `tool_name` against the registry and the scope against
section 4.2 (a `project` scope must name an existing project, else `404`), then:

- **With phone sync configured** (`SOTTO_SIDECAR_SOCKET` set), a `global` or
  `project` write goes through the change log, so the log stays the only place
  last-write-wins is decided and the phone sees the edit. The write is a
  `tool_toggle` change stamped with the Mac's endpoint id; the log's projection
  writes the row. `updated_at` (seconds) is the edit's clock when given; when
  omitted, the Mac stamps it now, or one millisecond past the record or row it
  replaces if that is later, so an unstamped Mac edit always wins (Mac writes are
  serialized, so two at once on one key cannot tie). A stale edit
  gets the winning row back; a stamped edit that loses to a newer delete has no
  row to return and is `409` `stale_tool_policy`. The Mac's endpoint id comes from
  the sidecar's `hello`, so a write waits up to 5 s for it, and otherwise answers
  `503` `sync_starting` having written nothing (the sidecar may start after the
  orchestrator). A write while the stores are locked (an encrypted store whose
  key has not arrived) is `503` `orchestrator_locked`.
- **Without phone sync** (no sidecar socket), and **always for a `chat` scope**
  (the sync wire has no chat scope), the row is written directly, last-write-wins
  on the row's `updated_at`: a stale edit does not clobber a newer one, and one
  with no `updated_at` is stamped now.

Either way, a write that names no `confirm` override keeps the current one (on the
log path, the stronger of the log record's and the row's), so a plain
enable/disable never silently clears a per-scope escalation, and the response is
the stored (winning) row. A Mac-side change may lower a confirmation; a phone's may
not (sync.md section 14).

A project's `tool_overrides` on `POST` and `PATCH /v1/projects` and a project
delete follow the same split (data-and-rest.md 4.1, 4.11, 4.12): with phone sync
configured, an overrides replacement publishes an upsert per changed tool and a
tombstone per dropped one (a `POST` whose publish fails removes the project it
just created before its `500`), a delete tombstones every live toggle record of the
project before the store delete and the memory sweep (so a later failure leaves no
live switch, and a retry finishes the delete), and all of them wait for the Mac's
endpoint id and answer `503` `sync_starting` in the same way, writing nothing.

A project- or chat-scope write that turns a **phone** tool on is refused `422`
`invalid_tool_policy` and writes nothing: `tool.invoke` carries no project or chat,
so the phone vetoes against its global toggle and the resolver ignores a narrower
`true` for it (section 4.2). A phone tool turns on only at global scope and can be
turned off at any scope. This
is the same rule `POST`/`PATCH /v1/projects` apply to `tool_overrides`
(data-and-rest.md 4.11), and those keys are checked against the registry too: an
unregistered name is `422` `unknown_tool`, the code this route uses.

#### Reading effective policy

```
GET /v1/tools/policy?scope=global
GET /v1/tools/policy?scope=project&scope_id=<project id>
```

The read side of the write-through, so a settings surface renders its toggles from
the canonical store instead of echoing what it last wrote. `scope` defaults to
`global`. It answers one entry per live registry tool (section 4.5), in registry
order:

```json
{
  "tools": [
    { "name": "send_sms", "executor": "phone",
      "row": { "enabled": true, "confirm": "always" }, "effective": true },
    { "name": "web_search", "executor": "mac", "row": null, "effective": false }
  ]
}
```

`row` is the policy row stored at **exactly** the requested scope, or `null` when
that scope states nothing for the tool (it inherits). `effective` is what a turn at
that scope would decide: the same `effective_enabled` layering the turn uses
(section 4.2, narrowest scope first, a phone tool's project `true` ignored), and
`false` for `web_search` while no search backend is configured, since the turn
withholds it from both tiers. `effective` is also `false` for every tool while tool
dispatch is off (section 2.3): nothing can run, so no turn would call it, whatever the
rows say. So a project view with no row for a globally enabled
tool reads `row: null, effective: true`.

`chat` is not readable here and, like a `scope_id` that does not match the scope
(absent for `project`, present for `global`), is `422` `invalid_tool_policy`. An
unknown project is `404`.

### 4.5 Catalog read

```
GET /v1/tools
```

Answers the whole registry (section 6), in declaration order, so a settings
surface that renders per-scope toggles reads what a tool *is* from the one source
of truth instead of shipping its own copy to drift. The mac-app's per-project
override editor is the first caller. Tools declared `available: false` are
omitted (section 6.3): the answer is what this build can run, so a caller never
renders a toggle that could not do anything.

```json
{
  "tools": [
    {
      "name": "send_sms",
      "display_name": "Send SMS",
      "description": "Send a text message to a phone number or known contact.",
      "risk": "high",
      "executor": "phone",
      "backed_by": "android.permission.SEND_SMS",
      "capability": "sms",
      "unavailable_reason": null
    }
  ]
}
```

Each entry is the descriptor's section 1.1 fields **minus `parameters`**, plus
`unavailable_reason`: the
callable JSON Schema exists so the model can invoke the tool, and a toggle list
has no use for it. Enablement is deliberately not part of the answer, because
there is no single answer: it is resolved per scope (section 4.2), and a caller
that needs it reads or writes the policy for the scope it cares about.

`unavailable_reason` is null when this Mac can run the tool, and otherwise a short
machine code. The one code today is `no_search_backend`, reported on `web_search`
while `SOTTO_SEARXNG_URL` is unset. A client treats an unknown code as a generic
"unavailable". The field is a fact about this Mac's configuration, so it does not
vary by scope and says nothing about enablement. It is additive: an older client
ignores it.

The route is read-only and its answer depends only on the Mac's configuration, so it
is safe on the same peer-authenticated data plane as the rest of the surface.

---

## 5. Risk-tier enum and confirmation policy

```
risk := "low" | "medium" | "high"
```

These map to the design's three risk dots (teal, amber, coral) on the Tools
screen.

| Tier | Meaning | Default confirmation | Examples |
| --- | --- | --- | --- |
| `low` | Read-only or trivially reversible; no privacy or money or messaging impact. | Never | timers, battery, web search, knowledge or RAG, clipboard read of own action |
| `medium` | Reads private data or makes a reversible change with some sensitivity. | Never by default, user may set "ask every time" per scope | read notifications, calendar write, read clipboard |
| `high` | Sends a message, places a call, spends, or changes device state via elevated access. Hard to undo or visible to others. | Always | send SMS, place call, Shizuku toggles, location |

Confirmation resolution per call:

```
requires_confirmation(tool, chat) =
    if confirm_override(tool, chat) == "always": true
    if confirm_override(tool, chat) == "never":  false
    else: tool.risk == "high"
```

`confirm_override` is resolved with the same chat-over-project-over-global
precedence as enablement (section 4.2), from the `confirm` column. A scope may
escalate (set a medium tool to `always`) but the orchestrator must not let an
override **downgrade a high-risk tool below confirmation** unless the user has
explicitly set `never` for that exact scope and tool. High risk defaults to
"ask every time," matching the design.

The orchestrator computes `requires_confirmation` and ships it in
`tool.invoke`. The phone honors it and may additionally prompt if its own local
policy is stricter, but must never execute a high-risk tool without a recorded
approval.

---

## 6. The v1 toolset

Derived from the design's tool table (section 12). All tools are off by default.
`capability` is the key the phone reports in `caps.report`; for Mac-side tools it
is null. Parameter schemas below are the v1 contract; full JSON Schemas live in
the orchestrator registry.

| name | display_name | risk | executor | backed_by | capability |
| --- | --- | --- | --- | --- | --- |
| `send_sms` | Send SMS | high | phone | `android.permission.SEND_SMS` | `sms` |
| `read_notifications` | Read notifications | medium | phone | notification listener | `notifications` |
| `place_call` | Place a call | high | phone | `android.permission.CALL_PHONE` | `phone_call` |
| `set_timer` | Set a timer | low | phone | `AlarmManager` | `alarms` |
| `set_alarm` | Set an alarm | low | phone | `AlarmManager` | `alarms` |
| `calendar_read` | Read calendar | low | phone | `READ_CALENDAR` | `calendar_read` |
| `calendar_write` | Write calendar | medium | phone | `WRITE_CALENDAR` | `calendar_write` |
| `open_app` | Open an app | low | phone | Android intent | `intents` |
| `start_navigation` | Start navigation | low | phone | Android intent | `intents` |
| `share_content` | Share content | low | phone | Android intent | `intents` |
| `read_clipboard` | Read clipboard | medium | phone | clipboard API | `clipboard_read` |
| `write_clipboard` | Write clipboard | low | phone | clipboard API | `clipboard_write` |
| `get_battery` | Battery status | low | phone | native API | `device_status` |
| `media_control` | Control media playback | low | phone | media session | `media` |
| `toggle_flashlight` | Toggle flashlight | low | phone | camera flash API | `flashlight` |
| `toggle_setting` | Toggle a system setting | high | phone | Shizuku | `shizuku` |
| `app_control` | Control an app (force stop, launch) | high | phone | Shizuku | `shizuku` |
| `set_location_mode` | Change location mode | high | phone | Shizuku or `ACCESS_FINE_LOCATION` | `location` |
| `web_search` | Search the web | low | mac | server | null |
| `knowledge_search` | Search your documents | low | mac | server (RAG on the Mac, not yet available: section 6.3) | null |

### 6.1 Sample parameter schemas

`set_timer` (low, no confirmation):

```json
{
  "name": "set_timer",
  "parameters": {
    "type": "object",
    "properties": {
      "duration_seconds": { "type": "integer", "minimum": 1, "description": "Timer length in seconds." },
      "label": { "type": "string", "description": "Optional label for the timer." }
    },
    "required": ["duration_seconds"],
    "additionalProperties": false
  }
}
```

`web_search` (low, Mac-side):

```json
{
  "name": "web_search",
  "parameters": {
    "type": "object",
    "properties": {
      "query": { "type": "string", "description": "The search query." },
      "max_results": { "type": "integer", "minimum": 1, "maximum": 10, "default": 5 }
    },
    "required": ["query"],
    "additionalProperties": false
  }
}
```

`place_call` (high, always confirm):

```json
{
  "name": "place_call",
  "parameters": {
    "type": "object",
    "properties": {
      "to": { "type": "string", "description": "Who to call: a phone number in E.164 form, a contact name, or a choice label from an earlier ambiguous answer, for example \"Mom (mobile)\" or \"Mom (mobile, #2)\"." }
    },
    "required": ["to"],
    "additionalProperties": false
  }
}
```

### 6.2 Notes on the v1 set

- Contacts: `send_sms` and `place_call` take `to` as a phone number or a contact name, and the
  phone resolves a name (the address book never leaves it). Number-shaped input ("+1 (415)
  555-0123", "415.555.0123") is normalized and used as is. Otherwise `to` matches a display
  name or nickname exactly, then a number label the owner was just offered (`Mom (mobile)`,
  or `Mom (mobile, #2)`), then whole leading words of a name, ignoring case, accents,
  punctuation, and emoji: "jose" finds "José García" and "mom" finds "Mom Smith", but "dan"
  never finds "Daniela". Every word of the query must be at least 2 characters (punctuation
  splits "D'Angelo" and "J. Smith" into one-letter words, which never match), so a fragment
  cannot text the wrong person or list the address book. A full name still matches exactly. A
  one-word name that matched is widened, never created (issue #450): it also offers every
  contact whose first name sounds the same (equal Metaphone, at most one letter apart, so "jon"
  offers both Johns and "sarah" offers Sara), and every one-word name it is a prefix of ("mo"
  offers Mom as well as Mo Khan), so the owner is asked instead of one being picked. No match is `bad_arguments`; more than one number is
  `ambiguous` (section 3.6). Resolution happens
  before the owner is asked to confirm, so the confirmation names the real recipient and an
  ambiguous or unknown name is refused without a card. Needs `READ_CONTACTS` (the `contacts`
  capability, section 4.3).
- Shizuku-backed tools (`toggle_setting`, `app_control`, and `set_location_mode`
  when it uses Shizuku) are all `high` and gated behind both the policy toggle
  and the `shizuku: true` flag in `caps.report`.
- `web_search` returns `ok` with an empty `results` list when the engines answered and found
  nothing. When the engines did not answer (blocked, rate limited, CAPTCHA) and no hit came
  back, it returns `unavailable` with error code `search_blocked` and a message telling the
  model not to retry or reword, so the model tells the user instead.
- Mac-side tools (`web_search`, and `knowledge_search` once it is built) never
  round-trip to the phone. The orchestrator executes them inline, so there is no
  `tool.invoke` on the control stream for them; their result goes straight back
  into the model loop.
- The design keeps UI-driving accessibility automation out of scope (GrapheneOS
  guidance). No accessibility-service tool exists in v1.

### 6.3 Declared but not yet available

The table above is the v1 declaration. An orchestrator build with no in-process
executor for a Mac-side tool marks that descriptor `available: false` and
**withholds it from every surface**:

- it is not in the callable tier and not in the OFF catalog, so the model is
  never told the tool exists (section 2);
- it is not in the `GET /v1/tools` catalog, so no settings surface renders a
  toggle for it (section 4.5);
- the policy write-through route rejects it as `unknown_tool` (section 4.4), so
  that path cannot create a `tool_policy` row pointing at it.

The reason is the two-tier contract itself: tier two exists to tell the model
about tools the user *could* turn on. A tool nothing implements can only ever
answer `unavailable`, so showing it teaches the model to promise something that
never arrives and invites the user to flip a switch that does nothing. Declaring
it (rather than deleting it) keeps this document and the registry in step, and
building the executor is a one-flag re-enablement.

The flag is deliberately scoped to `executor: mac`, because it is a property of
the build that runs the tool and the orchestrator only knows its own. A phone
tool with no device-side executor is the same false promise, but it is per device
and per app version, so the phone answers it: `caps.report` must not report a
capability the installed app cannot actually act on (section 4.3), and a call
that slips through still resolves to a terminal `unavailable` (section 3.6)
rather than failing the turn. A stale registry flag on the Mac cannot express
that, so it must not try.

Currently `available: false`:

| tool | why | unblocked by |
| --- | --- | --- |
| `knowledge_search` | No document store or RAG index exists to search; the design defers attachments and RAG past 1.0. | Building the document store plus the retriever behind it. |

---

### 6.4 Phone fast path preconditions

A spoken request in the fast-path grammar (`docs/specs/fast-path.json`, design `docs/superpowers/specs/2026-11-06-fast-path-design.md`) is run on the phone without a Mac turn only when every check below holds, in this order. Any failure declines silently and the utterance goes to the Mac as an ordinary turn, so the model's usual "turn it on in the sotto app" answer still applies.

1. The Settings toggle "Quick commands on this phone" (Voice defaults, on by default) is on, the phone is paired, no turn is streaming and no opened chat is loading.
2. The conversation's binding names no project or the default project. A binding to any other project declines, with or without a chat.
3. The tool is enabled in `ToolPolicyStore`, its stored `confirm` is not `always`, its capability is granted in the live `CapabilityProbe` snapshot, and it is not in `ToolInvocationHandler.LOCALLY_HIGH_RISK_TOOLS`.
4. No `tool_toggle` row in the phone's sync mirror, at global scope or at the scope of the resolved project (the default project's own rows included), is off or has `confirm: always`.
5. The executor's `prepare` answers `Ready`.

The run goes through `LocalToolRunner`, which shares the handler's precheck and execute guard (`GuardedToolExecution`) over the same executors as a Mac `tool.invoke`. Once the action has been attempted the utterance never also goes to the Mac: a failed or unavailable result is answered from the failure template. The time intent has no tool and skips checks 3 to 5. Typed turns and the composer's dictation never use the fast path.

After the reply the phone queues the exchange in its outbox and reports it to the Mac with `POST /v1/local-turns` (api.md 7.9), a failed attempt and the time reply included, so the Mac's chat and audit trail hold it. The outbox keeps at most 200 records, sealed at rest on the phone, sends them oldest first and one at a time off the completion path, and is emptied by unpairing and by "Erase everything". A phone-reported record is audited as `source` `phone` (7.1).

## 7. The audit trail

The epic's definition of done (issue #7) requires that "every invocation is
auditable." The orchestrator is the trust anchor and the one place that
dispatches tool calls (section 0.3), so it owns the canonical, **append-only**
audit trail. The phone keeps its own local record of elevated (Shizuku) actions;
that is a device-side convenience, not the canonical trail. The canonical trail
lives in the Mac store next to the policy it enforces.

The trail is append-only by design: there is no update path and no selective
delete, so a recorded entry cannot be altered or cherry-removed to hide an event.
It is immutable within its retention window (section 7.4) and therefore
trustworthy. It has two record kinds.

### 7.1 Tool-invocation records

One record per tool call the orchestrator dispatches, written after the call
reaches a terminal status. It captures what the model asked for, the policy the
orchestrator resolved, the human's decision, and the outcome.

Stored as a `tool_invocations` table behind the same store contract as the rest
of the persistence layer:

| Column | Type | Notes |
| --- | --- | --- |
| `id` | text | Record id (UUID v4), assigned by the store. |
| `chat_id` | text or null | The owning chat. A plain identifier, **not** a foreign key, so an audit row is never lost to a missing or later-deleted chat. |
| `turn_id` | text or null | The agent turn (control envelope `turn_id`). |
| `invocation_id` | text or null | The model `tool_calls[].id` (section 3.3). |
| `tool_name` | text | Registry `name` of the invoked tool. |
| `risk` | text | The resolved risk tier (section 5), or `unknown` for a call to a tool absent from the turn's callable set (refused before a tier is resolved). |
| `executor` | text | `phone` or `mac`, or `unknown` for a call to a tool absent from the turn's callable set (never dispatched). |
| `arguments` | json or null | The validated arguments, but **null by default**: the trail records argument *values* only under audit debug mode (section 7.4), since for a messaging tool an argument is the number and the message body. A call whose arguments fail validation is still recorded with `status` `error` and never dispatched. |
| `requires_confirmation` | bool | The resolved confirmation requirement (section 5). |
| `decision` | text or null | `approved` or `denied`, or null when no confirmation was required. |
| `status` | text | The terminal `tool.result` status (section 3.6): `ok`, `denied`, `error`, `unavailable`, or `timeout`. |
| `error_code` | text or null | The `error.code` on a non-ok status. |
| `peer_id` | text or null | The verified iroh peer NodeId that drove the turn. |
| `source` | text | `mac` for a call the orchestrator dispatched, `phone` for an invocation the phone ran itself and reported through `POST /v1/local-turns` (`api.md` 7.9). The orchestrator is the one place that dispatches, so a `phone` row is a different kind of evidence: the phone's own claim, with `executor` `phone`, `requires_confirmation` false, `decision` null, `risk` from the registry, `peer_id` the verified sender, and `created_at` the record's clamped time. Existing rows are `mac`. |
| `reused` | bool | True when a retried turn reused this call's result from an earlier run (`api.md` 7.7) and the tool was not dispatched again. The row records that the model made the call, not a second execution: count executions with `reused` false. Default false. |
| `created_at` | real | Unix seconds, assigned on record. |

### 7.2 Permission-grant records

One record per `caps.report` snapshot the phone sends (section 4.3), so the set
of granted capabilities and the Shizuku state are auditable over time. A snapshot
records the full granted list, so the trail is the sequence of states rather than
an inferred diff.

Stored as a `permission_grants` table:

| Column | Type | Notes |
| --- | --- | --- |
| `id` | text | Record id (UUID v4). |
| `peer_id` | text or null | The reporting iroh peer NodeId. |
| `granted` | json | The capability keys reported as granted at that moment. |
| `shizuku` | bool | Whether the Shizuku bridge was authorized at report time. |
| `created_at` | real | Unix seconds, assigned on record. |

### 7.3 Store contract and listing

Both tables are part of the store and **must pass a shared audit-log contract
test for both the SQLite (default and native) and the Postgres (container)
implementations**, with Alembic migrations for both, exactly as the policy store
does (section 4.2, Appendix D). The `AuditLog` interface exposes an append and a
newest-first listing (`created_at` then `id`, both descending, opaque-cursor
paginated) for each record kind; invocation listing accepts an optional chat
filter. The write-path wiring, that is, the dispatch loop recording each
invocation and the control-stream handler recording each `caps.report`, lands
with those slices; this contract is the persistence foundation they record into.

### 7.4 Retention and privacy

The trail records real actions, and for a messaging tool an argument is a phone
number and a message body, so the default posture is to prove that an event
happened without hoarding its content, and to keep the record only as long as it
is useful. There is no external reader to guard against: the Mac exposes no
internet-facing endpoint, so the only reader is the owner, on the box. Three
knobs, all owned by the deployment.

**Content: metadata by default, argument values only in an explicit debug mode.**
By default an invocation record stores everything except the argument *values*,
the tool, `risk`, `executor`, `requires_confirmation`, `decision`, `status`,
`error_code`, the ids, `peer_id`, and `created_at`, which is enough to prove what
ran, that consent was recorded for a high-risk call, and how it ended, without
retaining the number texted or the words sent. The `arguments` column is null in
this mode. A deployment may opt into **audit debug mode** (`SOTTO_AUDIT_DEBUG`,
off by default), which additionally records the full validated `arguments`
(potential PII). Debug mode is an *active state surfaced to the owner*, not a
silent flag: while it is on, the app and the logs state that the audit is
knowingly recording argument content.

**Retention: opt-in, off by default.** By default the trail keeps nothing:
`SOTTO_AUDIT_RETENTION` defaults to `off`, so no invocation or permission record
is written at all, the privacy-maximal stance that matches tools and memory both
being off by default. The owner opts in by setting a window, any duration in
minutes, hours, or days (`30m`, `24h`, `14d`), or `indefinite` for a complete
history at the cost of retained content. When a window is set, records older than
it are expired, and permission-grant snapshots (7.2) follow the same window.
"Auditable" (the epic #7 done-ness) is the *capability*: every dispatch still
passes the one point that can record it, so turning retention on turns that
capability into a kept trail; leaving it off is the owner's choice not to persist,
not a gap in the mechanism.

**Pruning: automatic sweep plus manual control.** A background sweeper enforces
the window on a fixed cadence, reusing the memory retention sweeper's shape (the
same periodic, thread-offloaded, failure-tolerant loop, memory.md section 3), so
an unattended box does not accumulate expired rows. The owner can also **clear**
the trail on demand, and **export** it (a local dump) before clearing. A clear is
all-or-nothing; there is still no path to delete an individual record.

**Reconciling with append-only (7).** The append-only guarantee holds for its
purpose: no record can be *updated* and none can be *selectively* deleted, so an
event cannot be altered or cherry-removed to hide it. Retention is a time-bounded,
all-or-nothing lifetime (expire past the window, or a full owner-initiated clear),
a privacy control over the trail's *duration*, not a tampering vector over its
*content*. Within its window every record stays immutable.

---

## Appendix A. End-to-end turn (enabled high-risk tool)

1. Orchestrator composes the prompt: enabled tools as OpenAI function schemas
   (tier one), disabled tools as a visible-only catalog (tier two).
2. Model returns an assistant message with `tool_calls` for `send_sms`.
3. Orchestrator validates `arguments` against the descriptor, resolves
   `requires_confirmation` (high tier, no override -> true), and sends
   `tool.invoke` over the control stream.
4. Phone shows a confirmation card and emits `tool.confirm_request`. Mac narrates
   the prompt.
5. User approves. Phone emits `tool.confirm_decision { approved }`, executes,
   then emits `tool.result { status: ok }`.
6. Orchestrator turns the result into a `tool` role message and runs the model
   again. The model produces the final spoken reply, streamed to TTS.

## Appendix B. Validation and error rules

- Arguments that fail schema validation are never dispatched; the orchestrator
  returns a synthetic tool message with `{"status":"error","message":"invalid
  arguments: ..."}` so the model can retry.
- A call to a tool that is not currently callable (policy-disabled or capability
  missing) is never dispatched; the orchestrator returns
  `{"status":"unavailable", ...}`; the turn's declared tool block does not change
  mid-turn.
- The phone independently refuses to execute a tool it believes is disabled or
  ungranted, returning `tool.result { status: unavailable }`. The Mac authority
  and the phone veto are both enforced (defense in depth).
- Protocol version mismatch (`v` unknown to the receiver) results in a
  `turn.cancel { reason: error }` and a logged warning.

## Appendix C. Confirmed external facts

- The OpenAI chat completions function-calling request shape
  (`tools[].type = "function"`, `function.{name, description, parameters}`),
  the assistant `tool_calls[].{id, type, function.{name, arguments}}` response
  with `finish_reason: "tool_calls"`, and the streaming delta shape (per-chunk
  `delta.tool_calls[].index` with `id`, `function.name`, and `type` only on the
  first fragment, and `function.arguments` accumulated across fragments) were
  confirmed against the current OpenAI chat completions specification and the
  OpenAI streaming documentation in June 2026. sotto adopts this shape verbatim
  at the model boundary, which keeps the orchestrator's existing
  OpenAI-compatible surface (`server/orchestrator/src/orchestrator/schemas.py`,
  `main.py`) consistent across the model side and the client side.

## Appendix D. Delivery and checkpoints

Per the project workflow: each issue PRs into its milestone or phase-N
integration branch and is auto-merged on a green gate, with one final PR per
milestone to `main`. The green gate for any change touching the policy store
must include the shared `ChatStore`-style contract test passing against both the
SQLite (default and native) and the Postgres (container) implementations, with
Alembic migrations applied for both. The tool-call and confirmation protocol
must ship with a fixture-based conformance test that exercises every message
type and status in section 3, runnable by both the Python and Kotlin sides
against the same recorded transcripts so the two implementations stay
compatible.

