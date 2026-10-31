# Sotto sync contract: phone and Mac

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
- `updated_by`: the `device_id` (endpoint id) of the writer.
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

- `next_cursor`: the `seq` the phone should store as its cursor after durably applying every change in `changes`. For an empty live push it equals the seq of the last change.
- `has_more`: `true` if more changes exist above `next_cursor` right now; the phone should immediately `pull` again with `since = next_cursor`.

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

Per pushed change, exactly one result:

- `applied`: the change won and was assigned `seq`. The phone clears the dirty flag and records `seq`.
- `stale`: the change lost LWW. The Mac includes the `winner` change record. The phone overwrites its local record with `winner` and clears the dirty flag. It advances its cursor to `winner.seq` only when that is the next seq after its cursor (`cursor + 1`): the cursor promises every seq up to it is applied (6.2), and a winner further up can sit above live changes still in flight, so jumping to it would make the next session pull from above them and never see them. Otherwise the cursor is left to the batches, and the winner may be pulled again later, which LWW makes harmless. The phone does **not** resend.
- `rejected`: the change is malformed or references a missing parent that will never arrive (Section 7.6). Carries a `reason` string. The phone moves it to a local dead-letter and surfaces it; it is not retried automatically.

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

Sent before closing the stream. Codes: `unauthorized`, `protocol_version`, `frame_too_large`, `bad_request`, `internal`.

## 6. Sequencing and the cursor

### 6.1 The sync sequence

The Mac keeps one monotonic integer counter, `seq`, in the canonical store. Every change the Mac accepts (whether it originated on the Mac or arrived via `push`) gets the next `seq`. `seq` never decreases and never reuses a value within an epoch. It is independent of `updated_at`: `updated_at` decides who wins, `seq` decides replication order and the cursor.

### 6.2 The cursor and checkpoint

The phone's **cursor** is the highest `seq` it has durably applied. It is the checkpoint for resuming: a reconnect resumes from `cursor`, never from scratch, unless `full_resync` is set. The cursor is a single integer persisted in Room (a one-row `sync_state` table holding `cursor` and `epoch`).

A phone is fully caught up when, after draining pulls, its cursor equals the `head` reported in `hello_ack` and no `batch` has `has_more = true`. From that point the Mac streams live `batch` messages and the cursor tracks `head` in near real time.

### 6.3 Live (server-initiated) updates

After the initial drain, while the session is open, the Mac sends a `batch` for every change it accepts from any source (its own agent loop, the mac-app, or another phone). This is how a Mac-side edit reaches the phone without polling. The phone applies and advances cursor exactly as for a pulled batch. The phone keeps pushing its own dirty records as the user makes them. The session is therefore a long-lived bidirectional stream, not a poll loop, while a chat is open; a background WorkManager job opens a short session to drain and push when no chat is open.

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

- `tool_id`: registry id of the tool.
- `scope`: literal `global` or a project id. Must match the id encoding (Section 3).
- `enabled`: boolean.
- `confirm`: `always`, `never`, or `default`. Optional per-toggle override of the tool's risk-tier confirmation policy; `default` means use the tool's built-in tier.

Toggles sync because the orchestrator builds the callable-function set from the effective enabled set (global toggle, then project override). The phone's DataStore remains the local UI source, but each toggle is also written through `SyncEngine` as a `tool_toggle` change so the Mac's system-prompt assembly sees the same switches.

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
- `rejected` is reserved for malformed changes (bad `entity`, missing required field, id encoding mismatch for `tool_toggle`), never for a merely missing parent.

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

The Mac canonical peer landed with issue #284 as three orchestrator modules plus one Alembic migration:

- `server/orchestrator/src/orchestrator/sync.py`: the wire. Length-prefixed framing (2.1), the change record and its per-entity field schemas (4, 7), the id encodings (3), and the LWW comparison (4.1).
- `server/orchestrator/src/orchestrator/sync_store.py`: the canonical change log. `apply_change`, `changes_since`, `head`, `epoch`, plus the tombstone GC horizon and its watermark (9.2), over an in-memory backend and a SQLAlchemy backend that serves SQLite and Postgres from one migration (`sync_records`, `sync_meta`). One shared contract suite runs every obligation in section 12 against all three.
- `server/orchestrator/src/orchestrator/sync_engine.py`: the session. `SyncSession` serves one peer stream (`hello`/`hello_ack` with the `full_resync` decision, `pull`/`batch`, `push`/`push_ack`, `ping`/`pong`, `error`), and `SyncHub` fans a change the Mac accepts out to every open session (6.3).

Three implementation notes that this contract permits but does not spell out:

1. **The change log is compacted.** One row per entity id holds that entity's latest change and the `seq` it was assigned; a second write to the same id takes a new `seq` and replaces the row rather than appending a version. A `pull` therefore returns each entity at most once. That is equivalent for a mirror, because LWW is whole-record (4.1) and an intermediate version has no standing once a newer one exists. Two consequences the implementation has to respect: `head` is the monotonic counter and can sit above every surviving row once a tombstone that held the newest `seq` is collected, so `has_more` is answered from the log rather than from `head`; and a batch that is lost in flight is not recovered by the next one, since the missed change's row now sits below the cursor that later batch carries, so a session that fails a live send stops streaming and lets the phone re-drain from its durable cursor.
2. **Ids are validated by encoding, not by UUID version.** Section 3 requires UUIDv7. The implementation enforces the canonical 36-character hyphenated form and the `tool:{scope}:{tool_id}` toggle encoding, but not the version nibble, because the Mac's pre-existing chat and project rows were minted as UUIDv4 and a version check would reject the canonical store's own history. New ids the orchestrator mints for this plane are UUIDv7.
3. **The GC watermark is what triggers a horizon resync.** Section 9.2 phrases the check as "cursor below the lowest surviving seq"; a compacted log has live rows at low seqs, so the store instead records the highest `seq` whose tombstone it has collected and resyncs a phone whose cursor is below that. Same intent, exactly: a phone that could have missed a collected delete cannot resume incrementally.

One rule this contract implies but does not state, and the implementation enforces:

- **A child that arrives after its parent's tombstone is cascaded immediately.** Section 7.6 says the Mac accepts and stores a child whose parent is missing or already a tombstone, and section 12 says LWW must be deterministic across insert order. Both hold together only if the stored child is then tombstoned by the same cascade the parent's delete would have applied had the child arrived first, unless the child's own `updated_at` beats the parent's delete, in which case it legitimately outlives it. Without that, `{project delete, then chat upsert}` would leave a live chat under a deleted project while `{chat upsert, then project delete}` would not.

Not yet implemented, and tracked separately:

- **The orchestrator's attachment.** The sidecar now serves `sotto/sync/1` behind the same admission as `sotto/ctrl/1` and hands each admitted stream to a local consumer through `control.attach {"alpn": "sotto/sync/1"}` (transport.md 2.6, 8.6). Nothing on the orchestrator calls it yet, so no production caller feeds `SyncSession` a stream. The engine takes a `SyncStreamLike` port (the same shape the tool-control plane uses), so attaching it is an orchestrator wiring change.
- **The phone mirror** (Room, cursor, dirty tracking, dead-letter) and **retiring the interim `PUT /v1/tools/policy` route** (7.4): issue #285.
- **Write-through from the existing `ChatStore` surfaces.** REST and agent-loop writes do not yet emit change records into the log, so the log carries only what a peer pushes or a caller publishes through `SyncHub`. Wiring the Mac's own writes is part of #285's scope.
