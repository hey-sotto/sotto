# sotto sync contract: phone and Mac

> Status: living contract. This document is the single source of truth for the phone-to-Mac sync protocol. It will change as the implementation lands. Two independent agents, one building the Mac (canonical) side and one building the phone (mirror) side, must be able to produce compatible code from this document alone. When this file and an implementation disagree, this file is the intent and the implementation is the bug, unless this file is updated in the same change.

## 1. Scope and roles

This contract covers replication of structured conversation state between the phone and the Mac. It does not cover the OpenAI-compatible chat completions surface, audio, STT, or TTS. Those ride a separate iroh ALPN and are out of scope here.

Two roles, fixed:

- **Canonical (Mac).** The orchestrator (`server/orchestrator/`) owns the source of truth. The default store is SQLite; the container variant is Postgres. Both sit behind the `ChatStore` interface in `server/orchestrator/src/orchestrator/store.py`. The Mac assigns the global sync sequence and retains tombstones.
- **Mirror (phone).** The Kotlin app keeps an offline-first Room mirror. It reads from Room, writes locally first, and reconciles to the Mac through `SyncEngine`. The phone never assigns a sync sequence.

The Mac is authoritative for sequencing only. It is not authoritative for content: a write that originates on the phone and a write that originates on the Mac are equal inputs to the same last-write-wins (LWW) rule.

Synced entities, exactly five plus tombstones:

1. `project`
2. `chat`
3. `message`
4. `tool_toggle`
5. `memory` (schema defined now, populated in the later memory release)

Binary file attachments and their embeddings are **out of scope for v1** of this contract. They sync as opaque blobs over a separate channel and are referenced by id only. Do not block conversation sync on file transfer.

## 2. Transport and auth

Sync runs over the iroh sidecar daemon, not over any per-language FFI. One Rust implementation of the sidecar serves the Mac orchestrator, the Kotlin app, and the Swift mac-app. Each process talks to its **local** sidecar over a local socket; the sidecars talk to each other over iroh QUIC.

- **iroh ALPN for sync:** `sotto/sync/1`. This is distinct from the chat ALPN (for example `sotto/openai/1`). Bumping the integer is the only way to make a breaking wire change.
- **Dialing.** The phone sidecar dials the Mac by its iroh endpoint public key (the `EndpointId`), using discovery or an explicit `EndpointAddr` with relay fallback. The Mac runs no public endpoint.
- **Auth.** Application-layer auth is the peer identity. The Mac holds an **allowlist of iroh peer public keys**. An incoming `sotto/sync/1` connection whose remote endpoint id is not on the allowlist is closed by the sidecar before any byte flows, with close code `1` and reason `peer_not_allowed` (code `2`, `peer_revoked`, for a revoked peer), exactly as on the data and control planes (transport.md 5.2); the phone's `tunnel.open` reports the same codes. There are no bearer tokens, because there is no public surface to defend with one.
- **`device_id`.** Every replica is identified by its iroh endpoint public key, rendered as the canonical lowercase `EndpointId` string. This value is the `device_id` and the LWW tiebreaker (Section 4). It is stable for the life of the keypair.

### 2.1 Local socket and iroh stream framing

The framing is identical on the local socket and on the iroh bidirectional stream, so the sidecar is a transparent relay. One sync session is one QUIC bidirectional stream (`open_bi`). Within that stream, messages are length-prefixed:

```
[ 4 bytes: body length, unsigned big-endian ]
[ N bytes: UTF-8 JSON object, no trailing newline ]
```

Max body length is 8 MiB. A receiver that reads a length over the max closes the stream with reason `frame_too_large`. JSON is compact (no insignificant whitespace requirement, but parsers must accept it). Every message object has a `type` field (Section 5).

## 3. Identifier scheme

IDs are created offline by whichever device creates the entity. There is no server-assigned id and no round trip to mint one.

- Every entity id is a **UUIDv7** rendered as the canonical 36-character lowercase hyphenated string, for example `0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f`.
- UUIDv7 is required (not v4) so ids sort by creation time, which gives messages a stable natural order without a separate sequence column and keeps B-tree inserts local on both SQLite and Postgres.
- Both devices may mint ids at any time, online or offline. Collisions are assumed impossible (122 random bits per id).
- `tool_toggle` is the one entity with a **deterministic** id rather than a random one, because a toggle is a single fact about a (scope, tool) pair and both devices must name it identically. Its id is the string `tool:{scope}:{tool_id}` where `scope` is the literal `global` or a project id, and `tool_id` is the registry id of the tool, for example `tool:global:send_sms` or `tool:0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f:calendar_write`. This id is stable and is what LWW resolves against, so flipping the same toggle on both devices converges instead of duplicating.

The wire and both stores key every entity on its id. The id is immutable once created.

## 4. The change record and conflict resolution

The unit of sync is the **change record**. It is the only shape that crosses the wire and the only shape stored in the change log.

```json
{
  "entity": "message",
  "id": "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f",
  "op": "upsert",
  "updated_at": 1719500000123,
  "updated_by": "k51qzi5uqu5d...endpointid",
  "seq": 44120,
  "fields": {
    "chat_id": "0190d3a0-1111-7000-8000-000000000001",
    "role": "user",
    "content": "What is left before the launch?",
    "created_at": 1719500000120
  }
}
```

Fields:

- `entity`: one of `project`, `chat`, `message`, `tool_toggle`, `memory`.
- `id`: the entity id (Section 3).
- `op`: `upsert` or `delete`. A `delete` carries no `fields` (the key is omitted or `null`).
- `updated_at`: the **LWW clock**. Unix time in integer milliseconds, stamped by the writer at the moment of the local write. Wall clock, not a logical counter. Both devices are assumed to run NTP; the tiebreaker below absorbs small skew.
- `updated_by`: the `device_id` (endpoint id) of the writer. On a `push` it must equal the peer's own verified endpoint id (the id the sidecar attached the stream with, Section 2): the Mac refuses a pushed change stamped with any other id, because `updated_by` is the LWW tiebreaker and a peer that could claim another device's id could win every tie as that device. The reply is `rejected` with `reason: "updated_by_mismatch"` (Section 5.6), the change never reaches the log, and the rest of the push is unaffected. The Mac's own changes carry the Mac's id, and a cascade tombstone carries the id of the device that requested the parent delete (Section 9.1), so neither is a pushed change. The `hello` `device_id` is informational only and is not used for this check.
- `seq`: the global sync sequence, an integer assigned by the Mac when it accepts the change (Section 6). It is **absent** on a change the phone pushes and **present** on every change the Mac emits.
- `fields`: the per-entity payload (Section 7), present only for `upsert`.

### 4.1 Last-write-wins rule

For a given `id`, the winning change is chosen by comparing the incoming change against the stored record:

1. Higher `updated_at` wins.
2. If `updated_at` is equal, higher `updated_by` (lexicographic compare of the endpoint id string) wins. This makes the outcome deterministic and identical on both devices regardless of arrival order.
3. A `delete` and an `upsert` are ordered by the same two keys. A newer delete beats an older edit; a newer edit beats an older delete (the entity comes back, which is the intended "I edited it after you deleted it" behavior).

LWW is **whole record**, not per field. The winning change replaces the losing record's fields entirely. There is no field-level merge. This keeps the rule trivial to implement identically on three platforms.

Because the rule keys on `updated_at` and `updated_by`, never on field *content*, sync is **opaque to whether the sensitive fields are stored as plaintext or ciphertext**. When the Mac runs the client-side-encrypted store (`docs/specs/config-and-secrets.md` section 8.2), the encrypt/decrypt happens at the store's column boundary, below sync: a `push`/`batch` value is compared and ordered by its timestamps exactly the same, and no sync path reads inside a field. So the encrypted store needs no sync change, and this is the contract that makes that true. The phone mirror keeps its own plaintext copy; the ciphertext is a Mac-at-rest property, not a wire property.

That applies to the Mac's own change log as well as to the entity tables it mirrors. The change log stores a copy of the same field values, so its payload column is sealed by the same switch, and it is decrypted at the column boundary before a change is framed onto the wire. Two consequences follow from the boundary sitting there. A `delete` clears the payload rather than sealing one, so a tombstone is a null payload at rest exactly as it is on the wire. And every decision the log makes about a stored record (the LWW comparison above, whether a parent is already a tombstone, tombstone GC) keys on the envelope alone, so it must not read the payload: those paths stay available while the store is locked or the key does not match, and only a pull and the winning record of a stale reply (Section 5.4) need the key.

A change that loses (its `updated_at`/`updated_by` is not greater than what is stored) is **dropped**: it is not applied and it does **not** get a new `seq`. The receiver tells the sender it was stale and includes the winning record so the sender can reconcile (Section 5.4).

## 5. Message types

Every message is a JSON object with a `type`. The phone is the connecting side and drives the session; the Mac may also send `batch` unsolicited once the session is established (Section 6.3).

### 5.1 `hello` (phone to Mac, first message)

```json
{
  "type": "hello",
  "protocol_version": 1,
  "device_id": "k51qzi5uqu5dgphone...",
  "cursor": 44119,
  "epoch": "0190c000-0000-7000-8000-000000000000"
}
```

- `cursor`: the highest `seq` the phone has durably applied. `0` means "I have nothing".
- `epoch`: the store epoch the phone last synced against (Section 8). `null` if the phone has never synced.

### 5.2 `hello_ack` (Mac to phone)

```json
{
  "type": "hello_ack",
  "protocol_version": 1,
  "device_id": "k51qzi5uqu5dmac...",
  "epoch": "0190c000-0000-7000-8000-000000000000",
  "full_resync": false,
  "head": 44230
}
```

- `full_resync`: `true` when the phone must discard its mirror and pull from `seq` 0. The Mac sets this when the phone's `epoch` does not match the Mac's current epoch, or when `cursor` is older than the tombstone GC horizon (Section 9), or when `cursor` is greater than `head` (impossible unless the phone synced against a different/restored store).
- `head`: the Mac's current maximum `seq`. The phone knows it is caught up on pulls when it has applied a `batch` whose `next_cursor` equals `head` and `has_more` is `false`.

If `full_resync` is `true`, the phone treats its effective `cursor` as `0` for the rest of the session and clears its mirror only after it has fully drained the resulting pull (so an interrupted resync does not leave an empty mirror).

The phone waits at most 10 s for `hello_ack`. The keepalive (5.7) starts only after the handshake, so without that bound a Mac that admits the stream and never answers (a sidecar newer than the orchestrator, an acceptor paused by a panic lock or still starting, a half-open link) would hold the session open forever and the phone would never redial. On expiry the phone closes the stream (its read is a blocking socket read that cancellation alone does not end) and reconnects on its usual backoff (Section 10 step 7).

### 5.3 `pull` (phone to Mac)

```json
{ "type": "pull", "since": 44119, "limit": 500 }
```

Requests changes with `seq > since`, in ascending `seq` order, up to `limit` (server may return fewer). `limit` is advisory; the server caps it at 1000.

### 5.4 `batch` (Mac to phone)

Response to `pull`, and also sent unsolicited for live changes.

```json
{
  "type": "batch",
  "changes": [ /* change records, ascending seq, each with a seq */ ],
  "next_cursor": 44230,
  "has_more": false
}
```

- `next_cursor`: the `seq` the phone should store as its cursor after durably applying every change in `changes`. For a live batch it is the seq of its last change. For a `pull` reply it is the seq of the last record the page passed, which is normally its last change but can be higher: a page passes over a record too large for any frame (a backstop, see 6.3), so `next_cursor` can advance past a skipped record, possibly on an empty page. A page that passed nothing returns `since`. The phone stores `next_cursor` verbatim either way.
- `has_more`: `true` if more changes exist above `next_cursor` right now; the phone should immediately `pull` again with `since = next_cursor`. The Mac may answer `has_more: true` when a live change was accepted while it was reading the page and was withheld because the phone had not finished draining; that page's successor can then be empty (or not contain the change) with `has_more: false`, and a phone must accept an empty page as normal and stop pulling when it sees `has_more: false`.

The phone applies each change to Room under the LWW rule, then advances its cursor to `next_cursor` in the **same transaction**. Cursor advance and data apply must be atomic so a crash never strands the cursor ahead of the data.

### 5.5 `push` (phone to Mac)

```json
{
  "type": "push",
  "changes": [
    {
      "entity": "chat",
      "id": "0190d3a0-1111-7000-8000-000000000001",
      "op": "upsert",
      "updated_at": 1719500009000,
      "updated_by": "k51qzi5uqu5dgphone...",
      "fields": { "project_id": null, "title": "Quick question", "created_at": 1719500009000 }
    }
  ]
}
```

A `push` carries at most **1000** changes (the pull page ceiling). A larger one is refused whole: the Mac sends `error` with code `push_too_large` and closes the stream, applying nothing, so a phone with more dirty records than that must send them in several pushes. A `push` whose `changes` is not an array is malformed as a message, so it is a `bad_request` `error` that ends the stream, like any malformed frame.

Each change must also fit a `batch` frame on its own once the Mac adds its `seq`: the 8 MiB frame ceiling less room for the batch envelope (the Mac budgets 8 MiB minus 4 KiB of change bytes per batch). A push frame can carry a change up to the full 8 MiB, so without this check a change in that window would be accepted into the log and then could never be sent to another phone. A change over the budget is refused per change with `rejected` and reason `too_large` (5.6), and nothing is written for it; the rest of the push is unaffected.

Changes carry no `seq`. The phone sends every locally dirty record. Order within a batch should be parent-before-child (project, then chat, then message) but the Mac must not rely on order for correctness (see Section 7.6 on dangling references).

The phone puts at most 500 changes in one `push` and sends the next chunk only after the previous `push_ack`, when the acknowledged records are no longer dirty. A phone with more dirty records than that (a long offline stretch, a first sync) therefore drains them over several pushes rather than sending one the Mac would refuse for its size. The wire carries no request id, so the phone keeps exactly one push in flight and takes the first `push_ack` after it as its answer; a `push_ack` that arrives with no push in flight (a duplicate or an unsolicited one) is ignored. A record an answered push leaves dirty and unchanged (a `stale` without a `winner`, an `applied` without a `seq`, an unknown status, or no result for it) is not resent on its own: it rides along with the next push a local write causes, and the next session tries it again, so a malformed answer can never make the phone push in a loop.

### 5.6 `push_ack` (Mac to phone)

```json
{
  "type": "push_ack",
  "results": [
    { "id": "0190d3a0-1111-7000-8000-000000000001", "status": "applied", "seq": 44231 },
    { "id": "0190d3a0-2222-7000-8000-000000000002", "status": "stale",
      "winner": { "entity": "message", "id": "0190d3a0-2222-7000-8000-000000000002",
                  "op": "upsert", "updated_at": 1719500050000, "updated_by": "k51qzi5uqu5dmac...",
                  "seq": 44232, "fields": { "...": "..." } } }
  ]
}
```

Exactly one `push_ack` per `push`, carrying exactly one result per pushed change, in push order. The ack never exceeds the frame ceiling: a `stale` result carries a whole record and a push holds up to 1000 changes, so the Mac sizes the results without their winners first and then adds winners in push order while the frame has room. A phone resolves each result by `id`.

- `applied`: the change won and was assigned `seq`. The phone clears the dirty flag and records `seq`.
- `stale`: the change lost LWW. The Mac includes the `winner` change record. The phone overwrites its local record with `winner` and clears the dirty flag. It advances its cursor to `winner.seq` only when that is the next seq after its cursor (`cursor + 1`): the cursor promises every seq up to it is applied (6.2), and a winner further up can sit above live changes still in flight, so jumping to it would make the next session pull from above them and never see them. Otherwise the cursor is left to the batches, and the winner may be pulled again later, which LWW makes harmless. The phone does **not** resend. The Mac may omit `winner` to keep the ack within one frame: once a winner does not fit, that `stale` result and every later one go without it. A `rejected` result echoes at most 128 characters of the pushed id and 256 of the reason (legitimate ids are far shorter), and if the results alone would still overflow the frame the Mac clips every result's id and reason the same way, so a push of junk cannot push its ack past the ceiling. A `stale` result with no `winner` leaves the phone's record dirty, so a later push re-sends it and is answered with the winner then (a later push heals it, not a pull).
- `rejected`: the change is malformed or references a missing parent that will never arrive (Section 7.6). Carries a `reason` string. The phone moves it to a local dead-letter and surfaces it; it is not retried automatically. Two reasons are fixed strings a client may match on: `updated_by_mismatch`, the change's `updated_by` is not the pushing peer's own endpoint id (Section 4); and `too_large`, the change is too large for any `batch` frame (5.5), so it could never be replicated. Every other `reason` is descriptive text for a human (the codec's description of the offending field) and must not be parsed.

The Mac assigns `seq` to applied pushes from the same monotonic counter it uses for its own changes, so a pushed change reappears in the phone's next `pull` with a consistent `seq`. A phone must tolerate seeing its own just-acked change again in a later `batch` (idempotent apply by LWW).

A record identical to a dirty local one (same `updated_at`, `updated_by`, op, and `fields`) is the phone's own push coming back, even though it only ties under LWW: a `push_ack` lost to a dropped link leaves the record dirty, and the next drain (or the `stale` answer to a re-push) returns that same record with its `seq`. The phone then clears the dirty flag and adopts the `seq`, in the drain and in the `stale` overwrite alike. Without this the record would tie, stay dirty, and be pushed again on every round.

### 5.7 `ping` / `pong`

```json
{ "type": "ping", "t": 1719500000000 }
{ "type": "pong", "t": 1719500000000 }
```

Either side may send `ping` on an idle stream (recommended every 20 s while a chat is open). A side that misses two consecutive expected `pong`s treats the link as down and tears the session down.

### 5.8 `error`

```json
{ "type": "error", "code": "protocol_version", "message": "server requires protocol_version 1" }
```

Sent before closing the stream. Codes: `unauthorized`, `protocol_version`, `frame_too_large`, `bad_request`, `push_too_large`, `internal`. The `error` is the last frame the Mac sends: everything already queued is sent before it, and nothing follows it. A session the Mac drops as stalled (6.3) ends with no `error` frame, since its stream is aborted.

## 6. Sequencing and the cursor

### 6.1 The sync sequence

The Mac keeps one monotonic integer counter, `seq`, in the canonical store. Every change the Mac accepts (whether it originated on the Mac or arrived via `push`) gets the next `seq`. `seq` never decreases and never reuses a value within an epoch. It is independent of `updated_at`: `updated_at` decides who wins, `seq` decides replication order and the cursor.

### 6.2 The cursor and checkpoint

The phone's **cursor** is the highest `seq` it has durably applied. It is the checkpoint for resuming: a reconnect resumes from `cursor`, never from scratch, unless `full_resync` is set. The cursor is a single integer persisted in Room (a one-row `sync_state` table holding `cursor` and `epoch`).

A phone is fully caught up when, after draining pulls, its cursor equals the `head` reported in `hello_ack` and no `batch` has `has_more = true`. From that point the Mac streams live `batch` messages and the cursor tracks `head` in near real time.

### 6.3 Live (server-initiated) updates

After the initial drain, while the session is open, the Mac sends a `batch` for every change it accepts from any source (its own agent loop, the mac-app, or another phone). This is how a Mac-side edit reaches the phone without polling. The phone applies and advances cursor exactly as for a pulled batch. The phone keeps pushing its own dirty records as the user makes them. The session is therefore a long-lived bidirectional stream, not a poll loop, while a chat is open; a background WorkManager job opens a short session to drain and push when no chat is open.

Live delivery never waits on a slow phone. Every message the Mac sends on a session except a final `error` (`hello_ack`, `pull` replies, `pong`, `push_ack`s, and live `batch`es) goes through a bounded per-session queue drained by a writer, in the order it was queued, which for live batches is the order the changes were sequenced. A phone that stops reading is therefore caught by the same send timeout whether it stalled on a live batch or on a reply, and however idle the session is. The Mac reads a phone's next request only once its reply to the previous one is written (or the session is dropped), so a phone that pipelines `pull`s without reading cannot pile pages up in the queue. A session that falls behind (the queue holds 64 unsent messages) or whose write does not complete within 5 seconds is dropped: the Mac aborts the stream (a graceful close would wait on the stalled peer) without an `error` frame and the phone reconnects and re-drains from its durable cursor. Frames the phone sent before the drop that the Mac had not yet read are discarded, not served: a `push` among them is not applied (it could never be acknowledged), so its records stay dirty and are pushed again after the reconnect. No `batch` frame exceeds the 8 MiB frame ceiling: the Mac splits a live fan-out, and trims a `pull` page, by bytes as well as by count (a trimmed page reports `has_more: true`). A change too large for any frame is refused when it is written (a pushed one gets `rejected` / `too_large`, 5.5; a Mac-side write fails before the log sees it), so the sync plane never puts one in the log. As a backstop for a record that reached the log some other way, the Mac logs and skips it: a live batch omits it, and a `pull` page passes over it, so that page's `next_cursor` advances past the skipped record, possibly on an empty page (5.4). The `hello` read is repeated up to 3 times if a live change lands inside it; if the log is still moving after that, the Mac reports the latest `head` read and does not start live streaming until the phone has pulled, so the phone's first drain finds the change.

## 7. Per-entity field schemas

`fields` for an `upsert`. All timestamps are integer Unix milliseconds. `updated_at` and `updated_by` live on the envelope, not in `fields`. Unknown extra keys must be preserved by a relay but may be ignored by a consumer of an older `protocol_version`.

### 7.1 `project`

```json
{
  "name": "Work",
  "instructions": "Tone: terse. Always include dates.",
  "tool_overrides": { "web_search": true, "send_sms": false },
  "created_at": 1719400000000
}
```

- `name`: string, required.
- `instructions`: string, may be empty.
- `tool_overrides`: object mapping `tool_id` to boolean. A derived, informational read: on the Mac it is built from the project's `scope='project'` `tool_policy` rows, and those rows (carried on the wire as project-scoped `tool_toggle` records, 7.4) are the source of truth, not this field. A consumer must not treat it as authoritative when it disagrees with the `tool_toggle` records. A phone tool may only be `false` here. May be empty.
- `created_at`: ms.

### 7.2 `chat`

```json
{
  "project_id": "0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f",
  "title": "Planning",
  "created_at": 1719400500000
}
```

- `project_id`: project id, or `null` for a chat that belongs to no project.
- `title`: string, may be empty (an untitled chat).
- `created_at`: ms.

### 7.3 `message`

```json
{
  "chat_id": "0190d3a0-1111-7000-8000-000000000001",
  "role": "assistant",
  "content": "Three open items: copy review, pricing, final QA.",
  "created_at": 1719500001000,
  "tool_calls": null,
  "tool_call_id": null
}
```

- `chat_id`: owning chat id, required.
- `role`: `user`, `assistant`, `system`, or `tool`.
- `content`: string. May be empty when `tool_calls` is present.
- `created_at`: ms. Combined with the UUIDv7 id this fixes message order.
- `tool_calls`: opaque JSON array passed through verbatim (OpenAI tool-call shape) or `null`. Sync treats it as an opaque blob and does not interpret it.
- `tool_call_id`: string or `null`, for a `tool` role result.

Messages are normally append-only, but an edit (for example finalizing a streamed assistant message) is a normal `upsert` resolved by LWW.

### 7.4 `tool_toggle`

```json
{
  "tool_id": "send_sms",
  "scope": "global",
  "enabled": true,
  "confirm": "always"
}
```

- `tool_id`: registry id of the tool: lower-case snake case of at most 64 characters (`^[a-z][a-z0-9_]{0,63}$`). Anything else is `rejected` at the codec, so junk never enters the log or replicates to a phone.
- `scope`: literal `global` or a canonical project id (anything else is `rejected`). Must match the id encoding (Section 3).
- `enabled`: boolean.
- `confirm`: `always`, `never`, or `default`. Optional per-toggle override of the tool's risk-tier confirmation policy; `default` means use the tool's built-in tier.

Toggles sync because the orchestrator builds the callable-function set from the effective enabled set (global toggle, then project override). The phone's DataStore remains the local UI source, but each toggle is also written through `SyncEngine` as a `tool_toggle` change so the Mac's system-prompt assembly sees the same switches. The Mac's own global and project switches (the mac-app, `PUT /v1/tools/policy`, a project's `tool_overrides`, a project delete) are `tool_toggle` changes too, published through the log with the Mac's endpoint id, so the phone sees them (section 14). Chat-scope switches are Mac-only and never sync.

The phone keeps each global toggle with its own `updated_at` and `confirm`, and reconciles that store with the mirror both ways under the rule of 4.1 (`ToolToggleSync`, a listener on each session):

- **Inbound.** A global `tool_toggle` the Mac sends (a pulled or live `batch` record, a full-resync record, or a `stale` winner) is applied to the phone's store when it is the mirror's winner for that id and it beats the stored toggle. A stored toggle carries no writer id, so on an equal clock it is compared as this phone's. A local edit is two steps (the store write, then the write-through that records it in the mirror), and a tap is stamped against the store, not the mirror, so mid-edit it can sit below the Mac's record in the store while the mirror is about to nudge the same edit above it. The store therefore holds one policy lock across both steps of every local edit and of the erase, and each reconciliation (the inbound apply and the seed) reads the store, checks the mirror and applies under that same lock. A reconciliation thus sees every local edit either in both places or in neither, and a tap that starts during a reconciliation waits for it and is then stamped past whatever it applied. Each apply is also a compare-and-set against the stored toggle the reconciliation read, as a second guard. Only `always`, `never`, and `default` are stored for `confirm`; any other value is stored as `default`. Project-scope rows and deletes are not applied: the phone's veto checks the global toggle only.
- **Seed.** Once each session's initial drain finishes, and before its first push, every global tool is reconciled: a stored toggle that beats the mirror's record (or has none there) is recorded as a dirty write with its own `updated_at`, and a mirror record that beats the stored toggle (or has no toggle on the phone) is applied to the store. The seed is conditional: unlike an ordinary local write it is never nudged past a newer record, so a value read before a later tap cannot overwrite that tap. The first sync is therefore the union of both sides ("on if on anywhere"), and a toggle flipped while the Mac was unreachable reaches it even after a relaunch emptied the in-memory mirror. A stored toggle whose identical edit the Mac already rejected (it sits in the dead-letter list) is not seeded again; a later edit is.
- **Erase.** The phone's "erase everything" records an explicit `enabled = false` toggle (confirm `default`), stamped at erase time and never at or behind the edit it replaces, for every tool with a global record on the phone or in the mirror, and writes each through the outbox. An empty store would read as "never touched" and let the next drain re-apply the Mac's older "on" rows; the recorded off beats them on both sides instead (default deny). The erase therefore keeps the toggle file (it now holds only these offs), so they survive a process death before they sync. It then empties the mirror (records, cursor, epoch, and dead letters) keeping only those offs as dirty records, so no other unpushed phone record reaches the next paired Mac. Reading the mirror's tools, clearing the store, and emptying the mirror run as one step under the policy lock, so a reconciliation cannot apply a Mac "on" in between whose mirror record the reset then drops. The erase also ends any live sync session first and holds new sessions off until it is done, so nothing the pre-erase session still has in flight (a late `push_ack`, a buffered batch) writes into the erased state.
- **Local edits** are stamped `max(now, stored updated_at + 1)`, so an edit made after a Mac edit from a clock running ahead, or two edits in one millisecond, still wins.

### 7.5 `memory`

```json
{
  "scope": "global",
  "content": "Prefers metric units.",
  "created_at": 1719600000000
}
```

- `scope`: literal `global` or a project id.
- `content`: string.
- `created_at`: ms.

Embeddings are derived on the Mac and are **not** part of the synced record. The Mac recomputes an embedding whenever it applies a memory `upsert`. The phone stores only the row.

### 7.6 Referential integrity and dangling references

A child can arrive before its parent (out-of-order push, or a parent that lost LWW and was deleted). Rule:

- The Mac **accepts and stores** a child whose parent is missing, assigning it a `seq`. It does not reject on a missing parent, because the parent may arrive in a later push or already be a tombstone. Foreign keys in the canonical store are therefore deferred or modeled as nullable-with-app-check, not as hard immediate constraints that would reject the change.
- The phone likewise stores the child and renders it under a placeholder parent until the parent arrives.
- `rejected` is reserved for malformed changes (bad `entity`, missing required field, id encoding mismatch for `tool_toggle`) and for a pushed change whose `updated_by` is not the pusher's own id (`updated_by_mismatch`, Section 4), never for a merely missing parent.

## 8. Store epoch

The Mac stores an `epoch`, a UUIDv7 generated when the canonical store is first created and regenerated whenever the store is reset or restored from a backup (any event that can rewind `seq`). The phone records the epoch it synced against.

On `hello`, if the phone's `epoch` differs from the Mac's current epoch, the Mac sets `full_resync = true`. This is the safety net against a Mac DB restore silently reusing `seq` values the phone has already seen for different content. After a full resync the phone stores the new epoch.

A **panic lock also bumps the epoch**. When the orchestrator locks (drops its in-RAM store key, `docs/specs/config-and-secrets.md` section 8.2, threat-model.md section 4), it regenerates the epoch while the store is still reachable, before closing the engines. A lock, and any restore or unlock that follows it, is exactly the class of event that can leave the phone's mirror ahead of or divergent from a store the Mac can no longer vouch for `seq`-for-`seq`, so treating it like a restore is the safe rule: the phone sees an epoch it never synced against on its next `hello` and does a `full_resync`. This is a coarse but correct response; the phone's mirror stays plaintext (it holds its own copy), so a full resync simply re-pulls from the now-unlocked Mac.

## 9. Deletion propagation (tombstones)

A delete is a change record with `op: "delete"`. The Mac retains a **tombstone**: a row keyed by id holding `entity`, `id`, `op = delete`, `updated_at`, `updated_by`, and the assigned `seq`. Tombstones replicate exactly like upserts (they carry a `seq` and appear in `pull` and live `batch`).

Applying a delete:

- **Mac:** mark the row deleted (soft delete) and keep the tombstone in the change log so it propagates. The live row is removed from query results.
- **Phone (Room mirror):** delete the row from Room. The phone does not need to keep its own tombstones, because the Mac is the authority on what has been deleted; the phone only needs the delete to win LWW locally against any concurrent local edit before removing the row.

### 9.1 Cascade

Deleting a parent cascades, but the cascade is made **explicit on the wire** so the mirror never has to infer it:

- When the Mac accepts a `delete` for a `project`, it also emits `delete` tombstones for every `chat` in that project and every `message` in those chats, each with its own `seq`, and the project's own `tool_overrides` are gone with the project, because they are its project-scope `tool_policy` rows, which the delete removes. Project-scoped `tool_toggle` and `memory` rows for that project are tombstoned too.
- When the Mac accepts a `delete` for a `chat`, it emits `delete` tombstones for that chat's messages.
- The cascade tombstones use the same `updated_at` as the triggering delete and `updated_by` of the device that requested the parent delete, so a concurrent edit to a child elsewhere is resolved by the normal LWW rule.

A phone that deletes a project locally may emit only the project `delete` (it does not need to enumerate children); the Mac performs and broadcasts the full cascade, and the children's tombstones arrive on the phone's next pull or live batch. The phone may optimistically remove children from Room immediately and rely on the incoming cascade to confirm.

### 9.2 Tombstone retention

Tombstones are retained for a **GC horizon of 90 days**, then garbage-collected. A phone whose `cursor` predates the horizon (it has been offline longer than 90 days) cannot be brought current incrementally, because some deletes it never saw may have been GC'd. The Mac detects this when the phone's `cursor` is below the lowest surviving `seq` and responds with `full_resync = true`.

## 10. Reconnect and backfill

1. The phone sidecar dials the Mac and opens a `sotto/sync/1` bidirectional stream. If the dial fails, the phone stays offline-first on Room and retries with backoff; the on-device fallback is unaffected.
2. The phone sends `hello` with its `cursor` and `epoch`.
3. The Mac validates the peer against the allowlist, checks `protocol_version`, and replies `hello_ack` with `head`, `epoch`, and `full_resync`.
4. The phone pulls (`since = full_resync ? 0 : cursor`) repeatedly until a `batch` returns `has_more = false`, applying each batch and advancing the cursor atomically.
5. The phone pushes all locally dirty records in `push` messages and processes each `push_ack` (clear dirty on `applied`, overwrite-and-clear on `stale`, dead-letter on `rejected`).
6. The session stays open. The Mac streams live `batch` messages; the phone streams `push` messages as the user writes. `ping`/`pong` keeps the idle stream alive.
7. On any stream error the phone returns to step 1. Because the cursor is durable and `push` is idempotent under LWW, resuming never loses or double-applies a change.

Backfill is the same path with `cursor = 0` (or `full_resync`): the phone simply pulls from the beginning. There is no separate snapshot format; a full backfill is a long sequence of `upsert` change records (live rows only) followed by the tombstones still inside the GC horizon.

## 11. Worked transcript

Phone has been offline; it has chats up to `seq` 44119 and one locally created chat the Mac has never seen. Meanwhile the Mac's agent loop appended an assistant message.

```
phone -> mac   {"type":"hello","protocol_version":1,"device_id":"...phone","cursor":44119,"epoch":"0190c0...000"}
mac   -> phone {"type":"hello_ack","protocol_version":1,"device_id":"...mac","epoch":"0190c0...000","full_resync":false,"head":44120}

phone -> mac   {"type":"pull","since":44119,"limit":500}
mac   -> phone {"type":"batch","changes":[
                  {"entity":"message","id":"0190d3a0-2222-7000-8000-000000000002","op":"upsert",
                   "updated_at":1719500050000,"updated_by":"...mac","seq":44120,
                   "fields":{"chat_id":"0190d3a0-1111-7000-8000-000000000001","role":"assistant",
                             "content":"Done, checklist saved.","created_at":1719500050000,
                             "tool_calls":null,"tool_call_id":null}}
                ],"next_cursor":44120,"has_more":false}
                # phone applies the message and sets cursor = 44120 atomically

phone -> mac   {"type":"push","changes":[
                  {"entity":"chat","id":"0190d3a0-9999-7000-8000-000000009999","op":"upsert",
                   "updated_at":1719500060000,"updated_by":"...phone",
                   "fields":{"project_id":null,"title":"Grocery list","created_at":1719500060000}}
                ]}
mac   -> phone {"type":"push_ack","results":[
                  {"id":"0190d3a0-9999-7000-8000-000000009999","status":"applied","seq":44121}
                ]}
                # phone clears dirty on that chat, records seq 44121, cursor now 44121

# later, user deletes a project on the phone
phone -> mac   {"type":"push","changes":[
                  {"entity":"project","id":"0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f","op":"delete",
                   "updated_at":1719500070000,"updated_by":"...phone"}
                ]}
mac   -> phone {"type":"push_ack","results":[
                  {"id":"0190d3a2-7c1e-7e6b-9f10-2a4b6c8d0e1f","status":"applied","seq":44122}
                ]}
mac   -> phone {"type":"batch","changes":[
                  {"entity":"chat","id":"0190d3a0-1111-7000-8000-000000000001","op":"delete",
                   "updated_at":1719500070000,"updated_by":"...phone","seq":44123},
                  {"entity":"message","id":"0190d3a0-2222-7000-8000-000000000002","op":"delete",
                   "updated_at":1719500070000,"updated_by":"...phone","seq":44124}
                ],"next_cursor":44124,"has_more":false}
                # Mac broadcast the explicit cascade; phone confirms removal, cursor = 44124
```

## 12. Canonical store obligations

The sync layer sits **above** `ChatStore` and extends it. The five entities and tombstones add these obligations to both the SQLite (default) and Postgres (container) implementations. A shared `ChatStore` contract test must exercise both and must pass identically.

The store must provide, in addition to the existing CRUD:

- `apply_change(change) -> ApplyResult`: apply one change under the LWW rule (Section 4.1), assigning the next `seq` on a win and persisting a tombstone on a delete. Returns `applied` with the new `seq`, or `stale` with the current winning change. Must be idempotent: re-applying the same or an older change is a no-op that returns `stale`. Must run in a single transaction.
- `changes_since(seq, limit) -> list[change]`: all changes (upserts and tombstones) with `seq` greater than the argument, ascending by `seq`, capped at `limit`. This backs `pull` and the initial backfill.
- `head() -> int`: the current maximum `seq`.
- `epoch() -> str`: the current store epoch (Section 8).

Sequencing requirements the contract test must assert on both backends:

- `seq` is strictly monotonic and never reused within an epoch.
- A delete produces a retrievable tombstone with a `seq` greater than the deleted row's last `seq`.
- A project delete produces cascade tombstones for its chats and their messages, and for its project-scoped toggles and memories (Section 9.1).
- LWW is deterministic across insert order: applying changes A then B yields the same stored state as B then A.
- `tool_toggle` ids are validated against the `tool:{scope}:{tool_id}` encoding and a mismatch yields `rejected`, not a silently divergent row.

Migrations for the new tables and the `seq`/`epoch`/tombstone columns are managed with Alembic, and the same migration set must apply cleanly to both SQLite and Postgres.

## 13. Versioning and delivery

- The wire is versioned by the ALPN integer (`sotto/sync/1`) and the `protocol_version` field. A breaking change bumps both. A consumer that receives a higher `protocol_version` than it supports replies `error` with code `protocol_version` and closes.
- Additive fields (new optional keys in `fields`, new message types a peer can ignore) do not bump the version; relays must pass unknown keys through unchanged.
- Per the checkpoint workflow, each issue implementing a slice of this contract PRs into the milestone/phase integration branch and auto-merges on a green gate, with one final PR per milestone to `main`.
- Model tags referenced elsewhere in the design (Gemma 4, Parakeet) are not yet verified as real pullable tags. They are irrelevant to this contract, and acquiring or verifying them is a human task, not an assumption this protocol depends on.


## 14. Implementation status

The Mac canonical peer landed with issue #284 as three orchestrator modules plus one Alembic migration; the `tool_toggle` projection followed as a fourth module and the acceptor that serves real phone streams as a fifth:

- `server/orchestrator/src/orchestrator/sync.py`: the wire. Length-prefixed framing (2.1), the change record and its per-entity field schemas (4, 7), the id encodings (3), and the LWW comparison (4.1).
- `server/orchestrator/src/orchestrator/sync_store.py`: the canonical change log. `apply_change`, `changes_since`, `head`, `epoch`, plus the tombstone GC horizon and its watermark (9.2), over an in-memory backend and a SQLAlchemy backend that serves SQLite and Postgres from one migration (`sync_records`, `sync_meta`). One shared contract suite runs every obligation in section 12 against all three.
- `server/orchestrator/src/orchestrator/sync_engine.py`: the session. `SyncSession` serves one peer stream (`hello`/`hello_ack` with the `full_resync` decision, `pull`/`batch`, `push`/`push_ack`, `ping`/`pong`, `error`), and `SyncHub` fans a change the Mac accepts out to every open session (6.3). The session verifies each pushed change's `updated_by` against the stream's attached peer id (Section 4), runs every store call on a worker thread, and exposes an `on_applied` hook (also on `SyncHub`) called for each change the log accepted as the winner and each cascade tombstone. A `SyncSession` is single-use: it serves one stream and refuses a second `serve`, so the acceptor constructs one per attached stream. `SyncHub.publish` raises `ChangeTooLargeError` for a Mac-side change too large for a batch frame (5.5, 6.3), writing nothing.
- `server/orchestrator/src/orchestrator/tool_projection.py`: the `tool_toggle` projection (7.4). `project_change`, run as the `on_applied` hook with the Mac's device id, mirrors each winning toggle onto `tool_policy`: `tool:global:X` to the global row, `tool:<project id>:X` to that project's row, `enabled` and `confirm` (`default` stored as null) with `updated_at` converted from ms to seconds, and a tombstone removes the row (the scope inherits). Four guards apply. A record older than the row it names is skipped, since the row was written outside the log after it. A phone-authored record (its `updated_by` is not the Mac's id) never lowers a confirmation (`always` over the tier default over `never`): it keeps an `always` row at `always`, stores a phone `never` as the tier default, and cannot remove an `always` row (the row takes the tombstone's time, so the refusal is recorded once); the rest of the record still applies, and only a Mac-authored change may lower the confirmation. Authorship is `updated_by` against the Mac's current endpoint id, so if that id ever changes, the Mac's older records read as phone-authored and can no longer lower a confirmation, which is the safe direction. A guard is logged at info only when it changes what is stored, so a repeated reconcile is silent. A record naming an unregistered tool or a project the Mac does not have stays in the log and is skipped with a log line. A phone tool switched on below global scope is not stored; any existing row for that project and tool is removed instead, so the scope inherits global and the Mac cannot disagree with the phone's mirror about that key; both startup passes also remove any such row already in the store (from the interim REST route or a migration), with one log line. Chat-scope rows never sync and are never touched. Because the log and the chat store are separate engines, two startup passes keep them in step: `backfill_tool_policy` publishes every global or project row the log does not name, or names with an older record (stamped `updated_at = row.updated_at * 1000` and the Mac's device id), so the first sync is the union of both sides' switches and a write that bypassed the log catches the log up, then `reconcile_tool_policy` rewrites those rows from the log's `tool_toggle` records, which heals a crash between an apply and its projection. Reconcile reads only toggle records (`SyncStore.changes_since` takes an `entity` filter), so no other payload is decrypted, and it runs only while the store is unlocked.

- `server/orchestrator/src/orchestrator/sync_acceptor.py`: the Mac serves `sotto/sync/1` end to end. `SyncAcceptor` starts in the orchestrator's lifespan whenever `SOTTO_SIDECAR_SOCKET` is set, independent of `SOTTO_TOOLS_ENABLED`, and does its work in the background so the server answers at once. It first asks the sidecar for the Mac's own endpoint id (the `hello` `node_id`, its `device_id` here), retrying any sidecar error (absent, refusing, or never answering `hello`) with a capped backoff (0.5 s doubling to 30 s) because launchd does not order the sidecar and orchestrator agents. It then keeps one `control.attach {"alpn": "sotto/sync/1"}` pending at all times: each stream it yields gets a fresh `SyncSession(sync_store, device_id=<Mac id>, hub=sync_hub, on_applied=<projection>)` as a tracked task, and it attaches again. Alongside the attach loop it runs the two `tool_projection` passes in order, the backfill and then the reconcile (the reconcile under the hub's ordering lock, so a concurrent Mac-side publish cannot interleave with it); a stream that arrives before the first attempt finishes waits for it, so no session is served ahead of the passes. Several phones are served at once through the one process `SyncHub` (owned and closed by the lifespan), whose own `on_applied` runs the same projection for Mac-side publishes. A failed attach (the sidecar restarting, say) backs off and attaches again on its own. The client checks the `alpn` the sidecar echoes in the `control.attach` answer (transport.md 2.6): when it is missing or names another plane, which is how a sidecar from before `sotto/sync/1` answers (it ignores the param and hands over the next `sotto/ctrl/1` stream), the client closes that stream and raises `SidecarAlpnMismatchError`, and the acceptor logs one error naming the cause (rebuild and restart the sidecar) and stops attaching for the rest of the process, so it never keeps taking the tool channel's control streams. The passes and Mac-side writes still run. The sidecar must therefore be updated before, or together with, the orchestrator. A phone that hangs up ends its session cleanly, and a stream that breaks mid-frame or resets is a lost peer, dropped quietly rather than reported as an internal fault. The acceptor treats the store as locked under a panic lock and also while field encryption is on but the phone has not delivered the key. While locked or paused, the attach loop keeps running and a new stream's `hello` is answered with `error {"code": "internal", "message": "locked"}` and the stream is closed, the passes wait for the unlock (and run again if a lock cut them short), and the projection hook stands down. A panic lock pauses the acceptor through a registered panic closer, which, run from the panic's worker thread, returns once the live sessions have ended and any `tool_policy` pass already running has finished (bounded at 2 s together), so no reconcile writes to a store the lock is closing. A pass that keeps failing for any other reason is retried with the same capped backoff; the first failure logs its traceback and each later one a debug line. `POST /v1/unlock` resumes it and reruns both passes, which writes whatever the hook skipped while locked. Shutdown cancels the sessions and the pending attach (closing its socket, so the sidecar never hands the next phone stream to a consumer that left) and waits for a reconcile already running on its worker thread. A change applied before the Mac's device id is known is not projected by the hook; the passes, which run after, write it. `SyncAcceptor.wait_for_device_id(timeout)` returns that id, waiting (bounded) for the sidecar's `hello` when it is not known yet; the event it waits on is kept across a restart, so a waiter from before one is woken by the next run. The lifespan's acceptor shares the process `SyncHub`, whose `on_applied` runs the projection through the acceptor.

- **The Mac's own `tool_policy` writes go through the log** (`rest.py` over `tool_projection.publish_tool_toggle`, `replace_project_toggles`, `tombstone_project_toggles`), so the log stays the only place a switch's last-write-wins is decided and the phone receives every Mac edit. `PUT /v1/tools/policy` at global or project scope, a project's `tool_overrides` on `POST` and `PATCH /v1/projects`, and `DELETE /v1/projects/{id}` each build a `tool_toggle` change stamped with the Mac's endpoint id and `SyncHub.publish` it; the hub's projection hook writes the row. `updated_at` is the body's own clock when it gives one (seconds, converted to ms), otherwise now, or one millisecond past the record or row it replaces when that is later, so an unstamped Mac edit is always the newest write; the read, the stamp and the publish run under one process-wide lock, so two Mac writes to one key at once cannot tie (a tie loses, 4.1). That section runs as one shielded task that keeps the lock until its publish lands, even when its caller is cancelled (a client that disconnects mid-request), since the hub finishes a publish its caller left; releasing the lock at the cancel would let the next unstamped write read the record before that publish applied, stamp the same time, and tie with it. An omitted `confirm` carries the stronger of the log record's and the row's, so a plain switch never resets an escalation (an explicit one is a Mac-authored change, which may lower it). A `tool_overrides` replacement publishes an upsert for each tool whose row or live record differs and a tombstone for every other tool the project has a row or a live record for; a project delete checks the project exists, then tombstones every live toggle record of the project (registered tool or not), then deletes it from the store, then sweeps its memories, so no reconcile or phone mirror keeps a switch for a project that is gone whichever later step fails, and since the tombstones are idempotent a delete that failed after them is retried cleanly. A `POST` whose toggle publish fails removes the project it just created (tombstoning any toggle already published) before its `500`, so a retry cannot duplicate it. A chat-scope `PUT` still writes its row directly (the wire has no chat scope). With no `SOTTO_SIDECAR_SOCKET` there is no sync, and these writes go straight to `tool_policy` as before. With one, a write waits up to 5 s for the Mac's endpoint id and otherwise answers `503` `sync_starting` having written nothing; a write while the stores are locked (an encrypted store whose key has not arrived) answers `503` `orchestrator_locked`.

Three implementation notes that this contract permits but does not spell out:

1. **The change log is compacted.** One row per entity id holds that entity's latest change and the `seq` it was assigned; a second write to the same id takes a new `seq` and replaces the row rather than appending a version. A `pull` therefore returns each entity at most once. That is equivalent for a mirror, because LWW is whole-record (4.1) and an intermediate version has no standing once a newer one exists. Two consequences the implementation has to respect: `head` is the monotonic counter and can sit above every surviving row once a tombstone that held the newest `seq` is collected, so `has_more` is answered from the log rather than from `head`; and a batch that is lost in flight is not recovered by the next one, since the missed change's row now sits below the cursor that later batch carries, so a session that fails a live send stops streaming and lets the phone re-drain from its durable cursor. For the same reason live batches must reach a phone in `seq` order: the Mac's store calls run on worker threads, so the hub serializes each write from its apply until its batch is queued on every session (a lock held by both a Mac-side publish and a session's push fan-out), and the changes of one push, its cascade included, are sorted by `seq` before they are mirrored or streamed. A session is registered with the hub before its `hello` reads the log, and re-reads until no live change was withheld during the read, so a change accepted inside the handshake is neither lost nor hidden behind the reported `head`.
2. **Ids are validated by encoding, not by UUID version.** Section 3 requires UUIDv7. The implementation enforces the canonical 36-character hyphenated form and the `tool:{scope}:{tool_id}` toggle encoding, but not the version nibble, because the Mac's pre-existing chat and project rows were minted as UUIDv4 and a version check would reject the canonical store's own history. New ids the orchestrator mints for this plane are UUIDv7.
3. **The GC watermark is what triggers a horizon resync.** Section 9.2 phrases the check as "cursor below the lowest surviving seq"; a compacted log has live rows at low seqs, so the store instead records the highest `seq` whose tombstone it has collected and resyncs a phone whose cursor is below that. Same intent, exactly: a phone that could have missed a collected delete cannot resume incrementally.

One rule this contract implies but does not state, and the implementation enforces:

- **A child that arrives after its parent's tombstone is cascaded immediately.** Section 7.6 says the Mac accepts and stores a child whose parent is missing or already a tombstone, and section 12 says LWW must be deterministic across insert order. Both hold together only if the stored child is then tombstoned by the same cascade the parent's delete would have applied had the child arrived first, unless the child's own `updated_at` beats the parent's delete, in which case it legitimately outlives it. Without that, `{project delete, then chat upsert}` would leave a live chat under a deleted project while `{chat upsert, then project delete}` would not.

The tool-control plane beside it (`sotto/ctrl/1`) now attaches the same way: the control channel keeps one `control.attach` pending from the lifespan, retries with the same backoff, and keeps the newest stream per peer (tools.md section 3.1), so the phone's `caps.report` reaches the Mac when the phone connects, not at the first tool call.

Not yet implemented, and tracked separately:

- **The phone's Room mirror** (the phone mirror is in memory today): issue #285. `PUT /v1/tools/policy` is log-backed (above) and stays as the mac-app's and scripts' write path.
- **Write-through from the other `ChatStore` surfaces.** Only `tool_policy` writes go through the log (above). Project, chat, message, and memory writes from REST and the agent loop do not yet emit change records, so for those entities the log carries only what a peer pushes. Wiring them is part of #285's scope.
