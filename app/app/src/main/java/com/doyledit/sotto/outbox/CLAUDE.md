# Outbox (`outbox/`): reporting phone-handled exchanges to the Mac

Read `app/CLAUDE.md` first. Contract: `docs/specs/api.md` 7.9 (`POST /v1/local-turns`) and the
fast-path design, section 2. The Mac never sees a fast-path exchange unless this reports it.

## What it does

- `ConversationViewModel.sendFastPath` queues one `LocalTurnRecord` per phone-handled exchange through
  `reportToMac` (a failed action too, with its status; the time has `tool` null). It runs after the
  reply is on screen, inside `NonCancellable`, so a cleared ViewModel (the wake overlay ending) loses
  nothing. `occurred_at` is taken before the action runs. A declined turn queues nothing.
- Routing is the conversation key, chat id, project id and wake flag, sent as `X-Sotto-*` headers only.
  The key changes only when the open chat does (`ChatManager`'s `cancelStream`), never on a completion's
  adoption, so two offline wake commands land in one hidden chat.
- `LocalTurnOutboxes` is the process-wide instance (one process, one writer under the mutex). The
  flusher has its own scope, sends oldest first and one at a time over `SidecarHttpExchange` (it closes
  the socket on cancel), and runs on a fast-path reply, the link coming online and a finished Mac turn.
  `enqueue` and `flush` never wait on a send. At most 200 records; the oldest go, counted by `OutboxLog`.
- The answers table (200/201, gone 404, other 404 and 405, 422, the rest) is the `LocalTurnOutbox`
  KDoc. A missing route halts the flusher under a persisted `peer|app version` stamp.

## Invariants and traps

- A record never reaches a Mac other than the one paired when it happened. `enqueue` stamps the peer
  (read on `io`) and drops the record when unpaired; `drain` drops a null-peer or other-peer record;
  `LocalTurnRequest.peer` makes `TunnelingLocalTurnTransport` refuse a send when the paired Mac changed
  mid-drain (the record stays queued). Unpair (`LocalDataEraser.unpairStores`) and erase clear the queue;
  a record in flight at that moment is not kept (`settle` checks it).
- A 2xx echo binds the key's queued records that name no chat, and `LocalTurnOutbox.echoes` publishes it:
  a ViewModel still on that key and still unbound adopts it through `reduceStreamEvent(Routed)`, so the
  next Mac turn carries `X-Sotto-Chat-Id`. A bound conversation or another key ignores it. Without this
  the sequential online case makes two Mac chats.
- Open race, accepted: a record still in flight while a completion creates the chat can file under a
  second chat. The adopted echo can also win over a completion's `Routed` chat (the conversation then
  shows the echo's chat while that completion's reply lives in another).
- Storage and Keystore faults are contained. `commit` saves first and sets the cache after, so a failed
  save leaves memory and file at the previous queue. A failed `enqueue` drops that exchange (no retry,
  no text logged); `reportToMac` catches it (cancellation rethrown) and the reply stays shown. A fault in
  a drain leaves the head queued and the flusher alive for the next trigger; a save that fails after a 2xx
  re-sends the accepted record, which the Mac stores once (unique on peer and `turn_id`).
- `local-turns.enc` is sealed with the Keystore KEK `sotto_local_turns_kek`. Where the Keystore is
  unusable `usableWrapper` stores it unwrapped (as the voiceprint does), so the owner's words are then in
  the clear. A transient failure on the first try retries with `reset = true`, which deletes the KEK and
  makes an existing sealed queue unreadable (read as empty). A corrupt file also reads as empty.
- Logs carry fixed words and counts, never a transcript, id or name. Audio is never stored.
- Tests use fake transports and `MemoryStore`; the Keystore wrapper and the real sidecar are device-only.
