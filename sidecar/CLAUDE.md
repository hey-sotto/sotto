# Sidecar guide

`sidecar/` is the Rust crate that owns the iroh endpoint and node identity (`sotto-sidecar`). The
Mac runs it in listen mode, the phone embeds it (see `scripts/build-android-sidecar.sh`), and the
orchestrator, the Kotlin app, and the Swift mac-app all talk to it over a local control socket
instead of binding iroh themselves. The root `CLAUDE.md` still applies. The wire contract is
`docs/specs/transport.md`; this file holds only the traps.

Gate: `cd sidecar && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test`.
**Run `cargo test`, not just `cargo test --lib`.** The integration tests in `tests/` (for example
`loopback.rs`) caught a bug the unit tests could not.

## Where things live

- `src/node.rs`: the endpoint, admission, tunnel bridge, ticket and address assembly, error
  mapping. `src/routing.rs`: the ALPN router (`AppStreamKind`).
- `src/control.rs` and `src/appctrl.rs`: the local NDJSON control socket and the app control
  streams. `src/trust.rs`: the allowlist file. `src/pair.rs`: the SAS pairing ceremony.
- `src/smoke.rs` and `scripts/sidecar-smoke.sh`: the packaged `sotto-sidecar smoke` gate.
- `tests/`: `loopback.rs`, `redial_self_heal.rs`, `redial_after_restart.rs`, `pairing.rs`,
  `security_invariants.rs`, `control_local.rs`, `tool_control.rs`, `trust_admin.rs`, `chunked_upload.rs`, `smoke.rs`.

## ALPNs and admission

- The sidecar serves three phone ALPNs: `sotto/data/1` (HTTP bridge to the orchestrator),
  `sotto/ctrl/1` (tool control), and `sotto/sync/1` (sync wire).
- A phone dial on `sotto/ctrl/1` or `sotto/sync/1` passes **exactly the data plane's admission**,
  in one `handle_app_stream_incoming(conn, AppStreamKind)`: allowlist and revoked check under the
  trust lock, the `last_seen` stamp, revocation teardown registration, the uni ack, and the
  stream-setup deadline. Do not fork a second admission path for a new ALPN.
- Each plane has its own queue and receiver. A local consumer takes streams with
  `control.attach {"alpn": ...}`: absent `alpn` means ctrl, `"sotto/sync/1"` means sync, anything
  else is `bad_params`. A sync stream can never reach the tool channel.
- The ALPN router is an **exhaustive match**. An ALPN with no route is closed with `unknown_alpn`
  (code 4), never bridged to the HTTP data path. The configurable data ALPN may not equal a
  reserved one. Keep the match exhaustive when adding an ALPN.
- An attach whose local client hangs up while waiting returns without taking a stream, so it cannot
  swallow the next phone stream. A queued stream whose connection already closed is
  skipped.
- Compatibility: an old sidecar ignores `alpn` and hands over the phone's next ctrl stream. The
  orchestrator detects that (`SidecarAlpnMismatchError`). Rebuild and restart the sidecar before
  updating the orchestrator on the mini.

## Pairing ticket and node address

- `Sidecar::node_addr()` sources the advertised address from the live `endpoint.addr()`
  (discovered home relay plus discovered and reflexive IPs), drops unspecified addresses, and uses
  a configured relay only when the endpoint has not learned one (`assemble_node_addr`). Building
  from static config minted tickets with `relay_url: null` and a `0.0.0.0` direct address, which
  a scanning phone cannot route.
- The ticket **bounds its direct addresses when a relay is present**
  (`ticket_direct_addresses`, `MAX_TICKET_DIRECT_WITH_RELAY`): link-local and unspecified dropped,
  ordered private IPv4, public IPv4, IPv6, then capped. Reason: a many-homed host (VPN, bridges,
  several IPv6) made the QR too dense for a phone camera. The relay guarantees connectivity and
  iroh hole-punches the real path later, so ticket directs are optional hints. With no relay the
  directs are load-bearing and are not capped.
- Loopback stays in the list. It is a dead hint to a remote phone but the only path for a
  same-host peer such as the integration tests. The `node.info` dial hint in the integration test
  is loopback-only for the same reason: the LAN address timed out on a host whose firewall drops
  inbound UDP (the mini).

## X-Sotto-Peer stamping

- The orchestrator's `enforce_peer_header` requires `X-Sotto-Peer`. The `sotto/data/1` bridge
  stamps the authenticated peer's NodeId on the request head and strips any client-supplied copy
  (`stamp_peer_header`, `read_and_stamp`, `http_method_prefix`).
- The stamp is **HTTP-conditional**. `read_and_stamp` peeks the first bytes and rewrites only when
  they begin an HTTP request. A non-HTTP tunnel (a raw byte round trip, as `loopback.rs` does)
  passes through untouched. An unconditional stamp stalled those round trips. This is a narrow
  carve-out of the opaque-bytes contract (transport.md 5.2).
- The bridge streams a chunked request body incrementally (`copy_bidirectional`, no buffering past
  the head) while the response is read concurrently. `chunked_upload.rs` proves it for 1, 3, 10
  and 30 s of paced pages, an early response before the body ends, a 5 s and 17 s gaps between pages
  (the 10 s and 30 s cases scale page count, not elapsed time), and a mid-body client drop
  (backend sees EOF, `active_tunnels` returns to 0 on both sides). The bridge has no idle timeout
  of its own; iroh 1.0.1 defaults apply (set by `QuicTransportConfig`, not by `bind_endpoint`):
  keepalive 5 s, path idle 15 s, connection idle 30 s. The keepalive resets the idle timer, so a
  silent gap survives (tested to 17 s). Not covered by a test: a relay-only path.
  `bind_endpoint` uses default TLS roots (iroh's local test relay is self-signed) and cannot clear
  IP transports. The bridge sits above the QUIC stream, so a relay changes latency, not framing.
- Phone clients open one tunnel per request, so stamping the first head suffices. Reusing one
  tunnel for a second request would need per-request stamping.

## Dial errors and refusals

- The listener refuses an unpaired peer by closing right after the handshake. A slow dialer would
  find the connection closed and report `dial_failed` instead of `peer_not_allowed` (the old
  `test_unpaired_dialer_is_rejected_with_no_acceptance` flake).
- **Every dialer-side step (`connect`, `open_bi`, the ack wait) must map a connection error
  through `map_conn_error`** (or `map_pair_conn_error` for pairing, which yields
  `pairing_expired` on a no-offer close), never straight to `dial_failed`. This makes a refusal
  read the same however fast the dialer is.

## QUIC and iroh traps

- **Closing a QUIC connection discards stream data the peer has not read yet.** The pairing
  confirm exchange therefore sends a one-byte ack after the decision byte and waits for the
  peer's ack before closing. Without it, whichever sidecar finished first destroyed its own
  decision in flight and trust committed on one side only (a ~17% flake). Any new
  sidecar-to-sidecar exchange whose last message matters must end the same way, or hand the close
  to exactly one side. Do not simplify the ack away.
- **`pair.cancel` after `pair.confirm` is a no-op that still answers `cancelled:true`.** The decision
  is already sent, so both sides still commit if the peer confirms. A UI must not offer it as an
  abort. A silent peer's window end reaches the waiting side as `pairing_mismatch`.
- **iroh selects one path per peer, not per connection.** The selected path is shared by every
  connection to that peer, so it can sit on another connection with a different address tuple,
  and then none of a new connection's own paths reads `is_selected()`. The `direct` flag
  (`peer.connected`, `tunnel.open`, `control.open`, `control.attach`) therefore goes through the
  pure `paths_are_direct`: the connection's own selected path when it has one, else direct only
  when every open path is IP. **Do not reintroduce a bare `is_selected()` read for `direct`.**
- The listener cannot fix this itself: only the client opens paths. `direct` means "proven
  direct"; `false` means "not proven" (transport.md 2.6).
- The Linux-only unit test `a_second_connection_off_the_selected_tuple_still_reports_direct`
  reproduces the shared selection with two same-key dialers on `127.0.0.1` and `127.0.0.2`. The
  integration flake (`test_peer_connected_exposes_direct_boolean`) reproduced on multi-homed Linux
  CI runners and in an OrbStack container with host networking, not on a Mac with one LAN address.
- The sidecar has no dialer-side `peer.connected` / `peer.disconnected` (only the listener emits
  `peer.connected`; `peer.disconnected` is emitted nowhere). The phone probes `GET /health`
  instead, and transport.md 2.6 records the intended semantics.

## Dialer endpoint self-heal

- The phone's sidecar builds one iroh endpoint per process, and a wedged one kept every dial
  failing for 18 hours until a force-stop (issue #68). `dial_admitted` counts consecutive failed
  `connect` calls (timeout or connect error; a `peer_not_allowed` or `peer_revoked` verdict proves
  the path and counts as success). At `REDIAL_FAILURE_THRESHOLD` (4) the **dialer role only**
  rebuilds the endpoint with the same secret key and config on the same bind address, at most
  once per `REDIAL_MIN_INTERVAL` (5 min, so an offline Mac costs one rebuild per interval). A
  pinned `SOTTO_IROH_BIND_PORT` is still held by the old endpoint, so that rebuild falls back to
  an ephemeral port.
- The endpoint lives in an `RwLock<Endpoint>`. Always go through `Sidecar::endpoint()`, which
  clones; never hold the lock across an await. The old endpoint is closed in the background after
  the swap, so a stream still on it ends with a connection error and Kotlin reconnects.
- The listener never rebuilds (its accept loop and inbound connections live on its endpoint).
- Each failed dial logs one `dial failed` line (error code, failure count, hint shape, local
  socket count, whether a home relay is known) and a rebuild logs one line with the last error.
  Keep keys, peer ids and addresses out of them.

## Trust admin

- `trust.revoke` persists the revocation and tears down live connections. Do not delete
  `trust.json` to unpair: the sidecar holds it in memory and rewrites it whole on the next
  pairing, resurrecting the old peer.
- `trust.rename` relabels trusted peers only (label trimmed, capped at 120 characters). A revoked
  entry answers `not_paired` so its audit record is not rewritten (transport.md 5.5).
- `last_seen` is stamped on every admitted inbound connection on `sotto/data/1` and
  `sotto/ctrl/1` (and sync, through shared admission), coalesced to one write a minute. The stamp
  lands in memory on the accept path and the fsync happens off it. A failed write is logged, never
  a refusal of an admitted peer. Keep disk I/O off the accept path.

## Smoke gate

- `scripts/sidecar-smoke.sh` runs `sotto-sidecar smoke` in the `Sidecar (Rust)` CI job against
  real listener, dialer, and intruder processes, covering transport.md 9.1 steps 1 to 5, 7, 8.
- Open: step 6 (relay fallback) runs only with `--relay-url` (needs a self-hosted `iroh-relay`).
  Step 7 becomes required with the two-host run (#14, #93).

## Keeping this file current

Edit this file in the same PR as the code it describes. Replace stale lines instead of appending
new ones. Record current behavior and traps, not history. Keep it under 400 lines.
