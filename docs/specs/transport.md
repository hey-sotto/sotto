# Sotto Transport and Sidecar Contract

> Status: living contract. This document is the source of truth for the iroh transport and its sidecar daemon. It will change as the implementation lands. When code and this document disagree, fix one of them in the same PR. No em dashes appear in this file by policy.

## 0. Scope and audience

This spec defines the network transport for Sotto and the local process that owns it. Two independent agents should be able to implement the two sides of any contract here (sidecar and caller, dialer and listener, Mac and phone) and produce compatible code without further coordination.

It covers:

1. The Rust **sidecar daemon** and the **local socket protocol** it exposes to the Python orchestrator, the Kotlin app, and the Swift mac-app.
2. **Node identity**: how a `NodeId` is generated, persisted, and advertised.
3. The **pairing and trust handshake**, the trust store format and location, revocation, and the first-contact MITM and replay posture.
4. **Relay policy** and how it reconciles with the "Mac exposes no public endpoint" invariant.
5. The **disposition of the old mandatory-Mullvad** anonymizing-exit guarantee.
6. A concrete **connectivity smoke test**.

### Locked decisions honored here

- Transport is **iroh** (peer-to-peer QUIC, dial by public key, self-hostable relay fallback). Not Tailscale, not Mullvad, not WireGuard.
- iroh is owned by **one Rust sidecar daemon** exposing a local socket. The Python orchestrator, the Kotlin app, and the Swift mac-app all talk to that sidecar. There is one Rust implementation, not a per-language FFI binding.
- App-layer authentication **is the iroh peer identity**: a public-key allowlist on the Mac. No bearer tokens, because the allowlist, not a network boundary, is the gate.
- The Mac **exposes no public internet endpoint by default**. A directly-reachable posture (a stable public address behind a single, allowlist-gated iroh port) is an explicit opt-in for users who want a relay-free direct link or already run other public home services; see section 6.4. The default stays no public endpoint.

### Terminology and the iroh naming note

Sotto speaks of a **NodeId** (the device's public key) and a **NodeAddr** (the public key plus any hints needed to reach it). iroh 0.95+ renamed these API types to `EndpointId` and `EndpointAddr`, with `Endpoint` as the top-level handle. This document keeps the Sotto-facing names `NodeId` / `NodeAddr` in the wire protocol because they are stable product vocabulary. Implementers map them as:

| Sotto term | iroh 1.0+ API type |
| --- | --- |
| NodeId | `iroh::EndpointId` (a `PublicKey`, ed25519) |
| NodeAddr | `iroh::EndpointAddr` |
| Endpoint handle | `iroh::Endpoint` |
| Ticket | `iroh_base` node/endpoint ticket (base32) |

Pin the exact iroh version in `Cargo.toml`; do not float. The contract targets iroh **1.0.x** (the first stable release; it carries the `EndpointId` / `EndpointAddr` rename above). An earlier draft of this spec named the then-unreleased 0.95 line; 1.0 is the shipped version the sidecar pins.

## 1. Roles and topology

Two trusted devices, one link.

- **Mac (listener / home node).** Runs the sidecar in **listen** mode. It binds an iroh `Endpoint`, accepts authenticated connections, and forwards their byte streams to the orchestrator's loopback HTTP server (`127.0.0.1:8000`). It never opens an internet-facing port.
- **Phone (dialer / client node).** Runs the sidecar in **dial** mode embedded in the Android app process (or as a bundled native library invoked over the same local socket; see 2.6). It dials the Mac by `NodeId` and exposes a local loopback proxy the app's HTTP client targets.
- **mac-app (Swift)** supervises the Mac-side sidecar and drives pairing UI. It is a control-plane caller of the sidecar, not a data-plane peer.

The data plane is deliberately dumb: once a peer is trusted and connected, the sidecar tunnels opaque bytes (the orchestrator's existing OpenAI-compatible HTTP/SSE traffic) over a single iroh QUIC connection. The transport adds **no** application semantics with one exception: on an accepted tunnel the listener stamps the authenticated peer's `NodeId` onto the forwarded HTTP request head as `X-Sotto-Peer` (stripping any client-supplied copy), so the orchestrator's fail-closed peer check is satisfied by the trust boundary rather than the client (5.2). SSE framing, chat completion shapes, and audio framing are defined by the orchestrator and app specs, not here.

```
  Android app process                         Mac mini
  ┌────────────────────┐                      ┌──────────────────────────┐
  │ app HTTP client     │                      │  orchestrator (FastAPI)  │
  │   → 127.0.0.1:PROXY │                      │   127.0.0.1:8000         │
  │ sidecar (dial mode) │===== iroh QUIC ======│  sidecar (listen mode)   │
  │   local socket: UDS │   direct or relay    │   local socket: UDS      │
  └────────────────────┘                      └──────────────────────────┘
            ▲                                              ▲
        control via local socket                  control via local socket
        (Kotlin)                                  (Swift mac-app, Python)
```

## 2. The sidecar daemon

### 2.1 Process model

One binary, `sotto-sidecar`, with a subcommand selecting role:

```
sotto-sidecar listen   --socket <path> --state-dir <dir> [--config <toml>]
sotto-sidecar dial     --socket <path> --state-dir <dir> [--config <toml>]
```

- The sidecar owns exactly one iroh `Endpoint` for its lifetime.
- It owns the node secret key and the trust store (see 3 and 5).
- It exposes a **control + data local socket** (see 2.2). All language clients use this one socket. There is no FFI.
- On the Mac it is supervised by the mac-app (or by the container's init in the Linux/Postgres variant). On the phone it is started and stopped with the app lifecycle.
- It is configured by CLI flags (`--socket`, `--state-dir`, `--key-file`, `--trust-store`, `--alpn`, `--relay-url`, `--bind-port`, `--backend`, `--config`), each of which falls back to its `SOTTO_*` environment variable from config-and-secrets.md section 4; an explicit flag overrides the env var. The supervisor sets the environment, so the env vars are the cross-process contract.

### 2.2 The local socket: transport and framing

**Transport.**

- macOS and Linux: a **Unix domain socket** at the `--socket` path. Default Mac path `~/Library/Application Support/SOTTO/sidecar.sock`; default Linux/container path `/run/sotto/sidecar.sock`. Permissions `0600`, owned by the service user. The socket is the trust boundary: anything that can open it is already local and authorized.
- Android: a Unix domain socket in the app's private dir (`filesDir/sidecar.sock`) when the sidecar runs as a separate process, or an in-process loopback TCP listener bound to `127.0.0.1` on an ephemeral port when embedded. Clients discover the port from the sidecar's `hello` (see 2.5). Loopback only, never `0.0.0.0`.

**Two channel types share the socket, distinguished at connect time by the first frame:**

1. **Control channel.** Request/response RPC plus a server-to-client event stream. Newline-delimited JSON (NDJSON). One JSON object per line, UTF-8, `\n` terminated, no embedded raw newlines (escape as `\n` inside strings). Max control frame 1 MiB.
2. **Data channel.** After a `dial` or `accept` opens a tunnel, the caller upgrades a socket connection to raw byte passthrough. Bytes written by the client are written verbatim to the iroh stream and vice versa. No additional framing is imposed by the sidecar; the carried protocol (HTTP/1.1 with SSE) frames itself.

A client picks the channel type with its first control message. To open a data channel it sends `tunnel.open` and, on `ok`, the **same socket connection** flips to raw passthrough for the rest of its life. Control RPC and data never interleave on one connection.

### 2.3 Control protocol: request and response

Every request is one JSON line:

```json
{"id":"<client-chosen string>","method":"<name>","params":{...}}
```

Every response is one JSON line correlated by `id`:

```json
{"id":"<same id>","ok":true,"result":{...}}
{"id":"<same id>","ok":false,"error":{"code":"<machine_code>","message":"<human text>"}}
```

Events (unsolicited, server to client) carry no `id` and use an `event` key:

```json
{"event":"<name>","data":{...}}
```

Rules:

- `id` is opaque to the server and echoed verbatim. Clients must make it unique per in-flight request on a connection (a monotonic counter as a string is fine).
- Unknown `method` returns `error.code = "unknown_method"`.
- Unknown fields in `params` are ignored. New optional fields may be added without a version bump. Removing or retyping a field is a breaking change and bumps `protocol_version` (see 2.5).
- Numeric timestamps are Unix seconds (integers) unless a field name ends in `_ms`.
- All binary blobs in JSON (keys, fingerprints, tickets) are encoded as noted per field (hex for raw keys, base32 for tickets, decimal digits for the SAS).

### 2.4 Error codes

A closed set. Clients switch on `code`, never on `message`.

| code | meaning |
| --- | --- |
| `unknown_method` | method not recognized |
| `bad_params` | params missing or malformed |
| `not_paired` | no trusted peer for the requested operation |
| `peer_not_allowed` | remote NodeId is not on the allowlist (listener side) |
| `peer_revoked` | remote NodeId was explicitly revoked |
| `dial_failed` | could not establish a connection (includes no route) |
| `dial_timeout` | connection attempt exceeded deadline |
| `pairing_expired` | pairing offer or window elapsed |
| `pairing_mismatch` | short-auth-string did not match |
| `already_pairing` | a pairing session is already active |
| `tunnel_closed` | the data tunnel ended |
| `internal` | unexpected sidecar fault |

### 2.5 Handshake: client hello

The first control request on any connection should be `hello`. It negotiates protocol version and returns the sidecar's identity.

Request:

```json
{"id":"1","method":"hello","params":{"client":"android-app","client_version":"0.3.1","protocol_min":1,"protocol_max":1}}
```

Response:

```json
{"id":"1","ok":true,"result":{
  "protocol_version":1,
  "role":"dial",
  "node_id":"d75a...e0",
  "sidecar_version":"0.1.0",
  "tcp_port":0
}}
```

- `protocol_version` is the single version both sides will use; it is within the client's `[protocol_min, protocol_max]` or the sidecar returns `error.code="bad_params"`.
- `node_id` is this sidecar's own NodeId (hex-encoded 32-byte ed25519 public key).
- `tcp_port` is non-zero only for the Android in-process loopback case; it tells the client which port future data connections use.

### 2.6 Method catalog

Control methods, grouped by surface. Full payload shapes follow in later sections where the operation is non-trivial.

**Identity and status**

- `hello` (2.5)
- `node.info` returns this node's `NodeId`, current `NodeAddr` (relay URL plus discovered direct addresses), and a shareable `ticket`.
- `status` returns endpoint health: bound, relay-connected, number of trusted peers, active tunnels. `active_tunnels` counts data-plane tunnels only (a dialer's `tunnel.open` on the data ALPN, a listener's bridged data connection); app-level streams, including a sync stream the phone opens through `tunnel.open`, are not counted.

**Pairing and trust** (section 3 and 5)

- `pair.offer` (listener) starts a pairing window and returns a ticket plus the SAS material.
- `pair.accept` (dialer) consumes a ticket, dials, and returns the SAS for the human to compare.
- `pair.confirm` commits trust after the human confirms the SAS matched.
- `pair.cancel` aborts an in-flight pairing.
- `trust.list` lists trusted peers.
- `trust.rename` relabels a trusted peer by NodeId (5.5).
- `trust.revoke` revokes a peer by NodeId.

**Data plane**

- `tunnel.open` (dialer) opens a QUIC connection to a trusted peer and upgrades this socket connection to raw passthrough.
- On the listener, inbound accepted tunnels are surfaced as `event:"tunnel.accepted"` and bridged to the orchestrator automatically; the listener exposes no `tunnel.open`.

**App-level streams** (the tool-control plane, tools.md section 3, and the replication plane, sync.md section 2)

These two planes are not HTTP and never touch the data bridge. Each is a QUIC bidirectional stream relayed as opaque bytes; the endpoints frame their own messages (1 MiB maximum on `sotto/ctrl/1`, 8 MiB on `sotto/sync/1`) and the sidecar never re-frames them.

- `control.open {node_id, node_addr?}` (dialer) dials a trusted peer on `sotto/ctrl/1`, waits for the listener's admission ack, answers `{direct}`, and upgrades this socket connection to raw passthrough. The dialer must write the first frame (QUIC does not reveal a bidirectional stream until its opener writes), which is the phone's `caps.report`. An `alpn` param is ignored: this method always speaks `sotto/ctrl/1`.
- To open a sync stream the phone uses `tunnel.open` with `"alpn": "sotto/sync/1"` (8.3). The dialer applies its own trust check, waits for the same admission ack, and the phone writes its `hello` after the `ok`.
- `control.attach {alpn?}` (listener) waits for the next admitted inbound stream on one plane, answers `{node_id, direct, alpn}` (`node_id` is the verified peer NodeId every frame inherits), and upgrades this socket connection to raw passthrough. `alpn` is `"sotto/ctrl/1"` (the default when absent or `null`, so callers from before the sync ALPN are unchanged) or `"sotto/sync/1"`; any other value is `bad_params`. A consumer that requests an `alpn` must check the echoed one: a sidecar from before the sync ALPN ignores the param and answers with the next `sotto/ctrl/1` stream and no `alpn` field, so a missing or different echo means the stream is on the wrong plane and must be closed unserved (the orchestrator raises `SidecarAlpnMismatchError` and stops attaching). Each plane has its own queue and its own receiver, so an attach for one plane is never handed the other's stream. Successive attaches take successive streams. If the local client hangs up while it waits, the attach ends without taking a stream, so an abandoned attach never swallows the stream the next attach is waiting for. A half-close of the client's write side reads as hanging up, so a consumer must keep its write side open until the answer arrives. One narrow window remains: a client that leaves after a stream is taken but before the answer is written loses that stream, and the phone redials. A queued stream whose connection already closed (the peer left, or `trust.revoke` tore it down) is discarded rather than handed out.
- On the listener, an inbound `sotto/ctrl/1` or `sotto/sync/1` connection passes exactly the data plane's admission (5.2): the allowlist and revoked check under the trust lock, the `last_seen` stamp (5.5), registration for revocation teardown (5.3), and the admission ack on a uni stream. The dialer then has `connect.ctrl_stream_deadline_ms` (default 10000) to open its stream and write, or the connection is closed. No event is emitted for these streams.
- The listener routes every inbound connection by its ALPN with no fall-through: pairing, app-control, sync, the configured data ALPN, and nothing else. A connection on any other ALPN is closed with code `4` and reason `unknown_alpn` and is never bridged. The configured data ALPN may not equal one of the reserved ALPNs (the sidecar refuses to start).

**Events**

- `event:"peer.connected"` / `event:"peer.disconnected"` with `{node_id, direct, relay_url}` where `direct` is a boolean: true means the connection is proven to carry its data over a direct (IP) path, false means a direct path could not be proven (the connection has no open path, or it has a relay path open and none of its own paths is selected), which includes but is not limited to riding the relay. The rule, used for every `direct` the sidecar reports (`peer.connected`, `tunnel.open`, `control.open`, `control.attach`): if one of this connection's own paths is the selected path, its kind decides; otherwise the connection is direct only when it has at least one open path and every open path is IP. The fallback exists because iroh selects one path per remote peer, shared across all connections to that peer, so the selected path can live on another connection (the long-lived control link, or a tunnel still closing) and none of this connection's paths reads as selected.
- `event:"tunnel.accepted"` (listener) with `{node_id}`.
- `event:"pairing.sas"` during pairing with the digits to display.

**Implementation state of the peer events (read before building on them).** Today only the listener emits `peer.connected`, once per accepted connection, and `peer.disconnected` is emitted by neither role. A dialer therefore learns nothing about its own link from these events. Two consequences for clients:

1. **A dialer must not derive link status from these events.** It has none to read. The Android client answers "can I reach the Mac right now" the direct way instead: it opens a tunnel and asks the orchestrator for `GET /health` (see api.md section 4), which is peer-exempt and proves the whole path, sidecar plus dial plus orchestrator. It probes on an exponential backoff while offline and not at all while online, re-checking when a turn fails.
2. **These are peer events, not tunnel events.** When the dialer half lands it should report peer *liveness* (the first live connection to a peer connects it, the last one to close disconnects it), because the data plane opens a fresh tunnel per HTTP request; a per-connection event stream would flap a client's link indicator around every message. `tunnel.accepted` already covers the per-tunnel case.

### 2.7 node.info example

```json
{"id":"7","method":"node.info","params":{}}
```

```json
{"id":"7","ok":true,"result":{
  "node_id":"d75a3f...e0",
  "node_addr":{
    "node_id":"d75a3f...e0",
    "relay_url":"https://relay.sotto.example",
    "direct_addresses":["192.168.1.42:51820","[2601:...]:51820"]
  },
  "ticket":"nodeac4h2...z2"
}}
```

The `ticket` is an iroh node/endpoint ticket: a base32 string that bundles the `NodeId`, the relay URL, and any known direct addresses, so a dialer can reach the node with no separate discovery step.

## 3. Node identity

### 3.1 Generation

On first start the sidecar generates an ed25519 secret key (`SecretKey::generate` with an OS CSPRNG). The public key is the `NodeId`. The key is never transmitted; only the public `NodeId` and `NodeAddr` leave the device.

### 3.2 Persistence

The 32-byte secret key is stored under `--state-dir`:

- **Mac:** the secret key bytes are stored in the **macOS Keychain** under a Sotto service item; the `--state-dir` holds only non-secret state (trust store, config). The mac-app owns the keychain entitlement. Rationale: the Keychain is the right home for a long-lived private key on macOS and survives app updates.
- **Linux/container:** `<state-dir>/node.key`, mode `0600`. In the Postgres/container variant the state dir is a mounted volume so the identity is stable across container restarts. Operators who want hardware-backed storage can override with a config hook later; out of scope here.
- **Android:** the secret key is stored via the Android Keystore (`AndroidKeyStore`) where possible; the sidecar receives a handle, not raw bytes, when running embedded.

The Mac Keychain and Android Keystore bullets are the target hardening for when the native mac-app and Android app own the identity. The daemon as built today implements the file path on every platform: it persists the raw key to `SOTTO_IROH_SECRET_KEY_FILE` (default `<state-dir>/node.key`), creates it `0600` atomically, and refuses to start if an existing key file is not owner-only.

The key file format is the raw 32 bytes (`SecretKey::to_bytes` / `from_bytes`), not PEM, to keep the Rust path trivial and language-agnostic. The identity is stable for the life of the install. Rotating it is a deliberate re-pairing event (see 5.4).

### 3.3 Advertising the Mac's address

By default the Mac never publishes a DNS name or opens a port. It advertises reachability two ways, both pull-based and both surfaced through `node.info`:

1. **At pairing time**, the ticket is shown as a QR code by the mac-app (see 4). This is the normal path and carries the relay URL plus current direct addresses.
2. **At dial time**, the dialer already holds the Mac's `NodeId` from pairing. It reaches the Mac through iroh discovery: the relay acts as a rendezvous so the dialer can find the Mac's current paths even after the Mac's LAN IP changes. The dialer never needs a fresh ticket after the first pairing; the `NodeId` is durable.

Direct addresses in the ticket are hints, not requirements. If they are stale (the Mac moved networks), the connection still completes via the relay and then upgrades to a direct path through hole punching when possible. Because they are hints, the ticket **bounds** them when a relay is present: link-local and unspecified addresses are dropped, and the remainder are ordered (private IPv4, then public IPv4, then IPv6) and capped to a small number, so the encoded ticket stays sparse enough for its QR to scan. A host with many interfaces (a VPN, container bridges, several IPv6 addresses) would otherwise produce a QR too dense for a phone camera to decode. When no relay is configured the direct addresses are the only way in and are not capped.

Optionally (the directly-reachable posture, section 6.4), the operator configures one or more stable public addresses via `SOTTO_IROH_PUBLIC_ADDRS`. The sidecar adds them to the `direct_addresses` it advertises in `node.info` and the pairing ticket, so a dialer reaches the Mac straight at that address with no relay rendezvous. This is what makes off-LAN direct connectivity deterministic rather than best-effort.

## 4. Pairing and trust handshake

### 4.1 Recommendation: QR ticket plus numeric short-auth-string confirmation

Sotto pairs by **scanning a QR code that encodes the Mac's iroh ticket**, then **confirming a 6-digit short-auth-string (SAS) shown identically on both devices**. The QR carries reachability; the SAS authenticates the channel against a man-in-the-middle.

Why this combination:

- The QR ticket removes all manual entry of a 64-hex-character key. The phone has a camera; the Mac has a screen. This is the lowest-friction high-fidelity transfer available between these two devices.
- A QR alone proves the dialer can reach *a* node, but not that the node it connected to is the one whose screen showed the QR. An on-path attacker who relays the pairing could interpose. The **SAS closes that gap**: both ends derive the same short code from the established session's channel binding, the human compares them, and a match proves there is no interposer. This is the same idea as the SAS in ZRTP and the emoji/number compare in Signal and modern SSH host-key confirmation.
- A 6-digit decimal SAS gives a 1-in-1,000,000 chance that a single MITM attempt passes undetected, and the pairing window is single-shot and short-lived (see 4.4), so an attacker gets one guess. That is acceptable for a two-device home pairing performed by the same person holding both devices.

Numeric SAS is chosen over an emoji SAS for unambiguous cross-platform rendering (Android and macOS render the same digits; emoji sets and skin-tone variants do not always match).

### 4.2 The flow

```
mac-app (listener)                          app (dialer)
   │  pair.offer ──────────────► sidecar       │
   │  ◄── ticket + window         (Mac)         │
   │  show QR(ticket) + "code will appear"      │
   │                                            │  user scans QR
   │                                            │  pair.accept{ticket} ──► sidecar (phone)
   │                                            │      dials Mac over iroh, ALPN "sotto/pair/1"
   │  ◄═══════════ iroh pairing connection ═══════════►  │
   │  derive SAS from channel binding           derive SAS from channel binding
   │  event: pairing.sas {digits:"418 209"}     event: pairing.sas {digits:"418 209"}
   │  human compares the two 6-digit codes                │
   │  pair.confirm{match:true} ─► sidecar       pair.confirm{match:true} ─► sidecar
   │  add phone NodeId to allowlist             add Mac NodeId to trust store
   │  ◄── ok                                     ◄── ok
```

Both sides must call `pair.confirm` with `match:true`. Either side sending `match:false` (or `pair.cancel`) aborts and adds nothing to either trust store; the sidecar returns `error.code="pairing_mismatch"` to the peer's pending confirm.

Trust must land on both sides or neither: an outcome where one store admits the peer and the other reports `pairing_mismatch` is a bug, not a tolerable race. On the wire the two sidecars exchange their decision bytes and then a one-byte acknowledgement before either closes the pairing connection, because closing a QUIC connection discards stream data the peer has received but not yet read. A side sends its ack only after reading the peer's decision, so waiting for the peer's ack proves the peer already holds ours. Losing the ack itself is harmless and its read is bounded. The wait for the peer's decision is bounded too: a side that has confirmed and hears nothing for the offer window (120 seconds) returns `pairing_expired` from its `pair.confirm` and adds nothing to its trust store.

### 4.3 The SAS derivation (must match exactly on both sides)

The SAS is derived from the pairing connection's TLS exporter so that an interposer cannot make both ends show the same digits without holding both sessions' secrets.

1. Export 32 bytes of keying material from the QUIC/TLS session using the standard exporter with label `"sotto-pair-sas-v1"` and an empty context, over the pairing ALPN `sotto/pair/1`.
2. Bind both identities: `material = HKDF-SHA256(exported, info = sorted(node_id_a_bytes, node_id_b_bytes))` where the two raw 32-byte NodeIds are concatenated in ascending byte order so both ends compute the same `info`.
3. Take the first 4 bytes of `material` as a big-endian `u32`, mod 1_000_000, zero-padded to 6 digits, displayed grouped `NNN NNN`.

Both sidecars implement this identically. The digits are emitted via `event:"pairing.sas"` and returned in the `pair.accept` / `pair.offer` result so a caller that prefers polling over events still gets them.

### 4.4 Pairing window and anti-replay

- A `pair.offer` opens a **single-use** window valid for **120 seconds** (`window_s` in the result, tunable in config). It accepts exactly one inbound pairing connection. After one connection or on expiry the offer closes and further attempts return `error.code="pairing_expired"`.
- The pairing ticket embeds a random 16-byte nonce. The listener remembers the nonce of the open offer and rejects any pairing connection presenting a different or already-consumed nonce. This defeats replay of a captured ticket after the window or after one use.
- The pairing ALPN (`sotto/pair/1`) is distinct from the data ALPN (`sotto/data/1`). A node will only run the pairing protocol while an offer is open. There is no standing pairing listener to attack.

### 4.5 First-contact MITM and replay posture, stated plainly

- **Confidentiality and integrity in transit:** every iroh connection is QUIC with TLS 1.3 and the peer's identity is its ed25519 key, so traffic is end-to-end encrypted and authenticated to a specific NodeId. The relay, when used, forwards ciphertext only and cannot read or alter content.
- **First contact (the only window of risk):** the QR transfer is trust-on-first-use for reachability, and the **SAS compare upgrades it to verified trust**. An attacker who fully relays the pairing must produce matching SAS digits on both screens without holding both session secrets; the channel-binding derivation makes that infeasible except by a blind 1-in-10^6 guess, and the single-shot short window allows exactly one attempt.
- **Replay:** the single-use nonce plus the short window plus the SAS channel binding mean a captured ticket cannot be replayed into a second trusted pairing.
- **After pairing:** trust is by NodeId. There is no TOFU after the first contact; every later connection is authenticated against the stored allowlist, so a swapped or spoofed key is rejected with `peer_not_allowed`.

## 5. Trust store

### 5.1 Location and format

The trust store is a small JSON file under `--state-dir`, not in the keychain (it holds only public data):

- Mac: `~/Library/Application Support/SOTTO/trust.json`
- Linux/container: `<state-dir>/trust.json`
- Android: app private `filesDir/trust.json`

Format, versioned, sorted by `node_id` for stable diffs:

```json
{
  "version": 1,
  "peers": [
    {
      "node_id": "a91c...7f",
      "label": "Pixel 8 (work)",
      "role": "dialer",
      "added_at": 1782931200,
      "added_via": "pair-sas-v1",
      "revoked": false,
      "revoked_at": null,
      "last_seen": 1782934800
    }
  ]
}
```

- On the **Mac (listener)** this file **is the allowlist**. A peer is admitted only if its `node_id` is present and `revoked` is false. This is the app-layer auth: there are no tokens, the NodeId is the credential.
- On the **phone (dialer)** the same file records which Mac(s) it trusts to dial.
- `role` records the peer's role at pairing time. `added_via` records the pairing method for forward compatibility (a future method bumps the tag).
- `last_seen` is Unix seconds of the peer's last **admitted** connection, or absent/null if it has never connected. It is written after the allowlist check passes, never before, so it records admissions and not rejected dial attempts. A file written before the field existed parses with `last_seen` absent.
- Writes are atomic (write temp, fsync, rename). The file is mode `0600`.

### 5.2 Enforcement point

The listener installs an accept-time check: on every inbound QUIC connection on `sotto/data/1`, `sotto/ctrl/1`, or `sotto/sync/1`, read the remote `NodeId`, look it up in the trust store, and drop the connection before any data flows if it is absent or revoked (close code `1`, reason `peer_not_allowed`, or code `2`, reason `peer_revoked`). Emit no `tunnel.accepted` event in that case, and hand no stream to a `control.attach` consumer. The dialer reports that verdict (`peer_not_allowed` or `peer_revoked`) whichever step the close interrupts, the end of `connect`, the stream open, or the wait for the admission ack, so the code a refused client sees never depends on how quickly it was scheduled; a pairing dial likewise reports a no-offer close as `pairing_expired` at any of those steps. This check is the entire authentication system; it must run before the connection is bridged to the orchestrator.

Once admitted, the listener stamps that same `NodeId` onto the tunneled HTTP request head as `X-Sotto-Peer` before forwarding it to the orchestrator, stripping any client-supplied copy first so a trusted peer cannot assert another peer's identity. The orchestrator requires this header (its loopback surface is otherwise reachable only by a local process), so the stamp is what lets the fail-closed peer check stay armed without the client having to supply its own identity. The stamp is HTTP-conditional: a tunnel whose first bytes are not an HTTP request (a raw byte stream) stays fully opaque and passes through untouched, so the data-plane contract is unchanged for non-HTTP traffic.

### 5.3 Revocation semantics

`trust.revoke {node_id}`:

1. Sets `revoked:true` and `revoked_at` for the peer (it is not deleted, so the audit trail and label survive; a later `trust.forget` may hard-delete, out of scope now).
2. **Immediately tears down any live connection** from that NodeId. Revocation is not lazy; a revoked peer is disconnected within the current connection, not merely at next dial.
3. Subsequent dials from that NodeId are refused with `peer_revoked` (distinct from `peer_not_allowed` so the UI can say "you revoked this device" versus "unknown device").

Revocation is one-directional and local: revoking on the Mac stops the phone from using the Mac; the phone's own trust file is unaffected until it too revokes or re-pairs. There is no central revocation list because there is no central anything.

### 5.4 Re-pairing and key rotation

Rotating a node's secret key (deliberate, rare) produces a new `NodeId` and invalidates all existing trust entries that referenced the old one. The flow is: rotate, then run pairing again. There is no automatic key continuity; this is intentional so a stolen device cannot silently re-establish itself.

### 5.5 Labels and last-seen (device management)

The trust store is what a device-management UI reads (the mac-app's Devices pane). Two operations exist beyond listing and revoking, and both are cosmetic by design: neither can grant access, so neither is a security decision.

`trust.rename {node_id, label}`:

1. Applies only to a **trusted (non-revoked)** peer. A revoked entry is kept for the audit trail, and relabelling it would rewrite that record rather than name a device the user still has, so it answers `not_paired`.
2. The label is trimmed of surrounding whitespace and must be 1 to 120 characters after trimming; anything else is `bad_params`. The bound is not a security control, it keeps a human-chosen string from growing a file that every inbound connection reads.
3. Returns `{node_id, label}` with the stored (trimmed) label. The write is atomic like every other trust-store write (5.1).

`last_seen`:

1. Is stamped by the **listener** on every inbound connection that passes the allowlist check, on both `sotto/data/1` and `sotto/ctrl/1`, immediately after admission and before the connection is bridged.
2. Is coalesced: a peer whose stored `last_seen` is between 0 and 60 seconds old is not rewritten. A client that reconnects in a tight loop would otherwise fsync the trust file per attempt, and a device list up to a minute behind reads the same to a human. A stamp *ahead* of the clock (an NTP step, a restored backup) is replaced rather than coalesced against, so a clock that jumped cannot freeze `last_seen` at a future value.
3. Is stamped in memory on the accept path and persisted **off** it. The in-memory store is what `trust.list` reads, so the write only has to survive a restart; running two fsyncs inside the handshake, under the lock that gates admission, would stall every concurrent accept on the latency-critical voice path.
4. Is best effort. A failed write is logged and dropped; the connection is already admitted, and refusing a trusted peer because a display timestamp could not be persisted would turn a full disk into an outage.

There is no `last_seen` for outbound dials on the dialer side: the phone knows perfectly well when it last talked to its Mac, and the pane that needs this lives on the Mac.

## 6. Relay policy, connectivity postures, and the no-public-endpoint default

### 6.1 What the relay is and is not

An iroh relay is a rendezvous and ciphertext-forwarding server. It helps two peers discover each other and hole-punch a direct path, and if hole punching fails it forwards their already-encrypted QUIC packets. It is **not** a control plane, it never holds either node's secret key, and it **cannot decrypt traffic**. Using a relay does not give any third party access to plaintext, identity secrets, or the ability to impersonate a peer.

### 6.2 Default and configuration

- **Default:** Sotto ships pointed at a relay so that out-of-the-box pairing and off-LAN connectivity work. The self-host story is the priority, so the documented and recommended configuration is a **self-hosted relay** the user runs (a single `iroh-relay` binary, optionally in the compose stack). The community/free relay is acceptable as a zero-config starting point and is explicitly safe because it only ever sees ciphertext.
- **Config keys** (sidecar `--config` TOML):

```toml
[relay]
mode = "custom"                         # "default" | "custom" | "disabled"
url  = "https://relay.sotto.example"    # required when mode = "custom"

[connect]
dial_timeout_ms = 10000
prefer_direct = true                    # attempt and keep a direct path when available
```

- `mode = "disabled"` forces direct-only (LAN, or a manually reachable public address). Off-LAN connectivity then depends on a working direct path: reliable when the Mac has a stable public address (the directly-reachable posture, 6.4), best-effort otherwise.

### 6.3 How relay reconciles with "the Mac exposes no public endpoint"

The invariant holds because the Mac is always the one that **dials out to** the relay and **holds open** that outbound connection; it never accepts unsolicited inbound connections from the public internet. There is no listening port on a public interface, nothing to port-forward, and nothing to find with a scan.

- The relay sees only an outbound, Mac-initiated, TLS connection and a NodeId. It cannot reach back into the Mac except along that Mac-initiated path.
- A dialer reaches the Mac **through** the relay's rendezvous, then ideally upgrades to a hole-punched **direct** path (LAN or NAT-traversed). Even on the direct path the listener still enforces the NodeId allowlist (5.2), so direct reachability is not the same as access.
- Therefore "reachable from anywhere" and "no public endpoint" coexist: reachability is brokered by an outbound relay connection and gated by public-key auth, not by an open inbound port.

The `peer.connected` event's `direct` flag lets the UI show whether the current session is direct or relayed, which is useful for diagnostics and for the user's understanding of their own latency. A `false` reads as "not proven direct" rather than "certainly relayed" (see section 2.6 for the exact rule).

### 6.4 Directly-reachable posture (opt-in)

The default posture keeps the Mac outbound-only: it dials the relay, holds that connection open, and is never directly addressable from the internet (6.3). Some users prefer the opposite tradeoff, a **stable, directly reachable Mac**, because it removes the relay from the path entirely (no third party even on the fallback), gives deterministic low latency, and reuses reachability they may already want for other self-hosted services. This is a first-class, supported option, not a workaround.

**How it works.** Give the Mac a stable public address and pin it:

1. Make the Mac reachable at a fixed address: dynamic DNS plus a router rule forwarding **only** the iroh UDP port (`SOTTO_IROH_BIND_PORT`, set to a fixed value) to the Mac, or a real public IP. Some commercial VPNs (including Proton VPN) also offer port forwarding on their P2P servers, which works but hands you a rotating port.
2. Advertise it: set `SOTTO_IROH_PUBLIC_ADDRS` so the sidecar includes those addresses in `node.info` and the pairing ticket (3.3).
3. Pin it on the dialer: the phone stores the Mac's `NodeAddr` (its `NodeId` plus that direct address) from pairing and dials it directly.
4. Optionally set `relay.mode = "disabled"` for a strictly relay-free link, or leave a relay configured as a backup.

Because one side (the Mac) is now publicly reachable, **no hole punching and no relay rendezvous are needed**: the phone simply makes an outbound connection to the Mac's address. That works from cellular CGNAT and from inside a client-side commercial VPN (the phone's traffic is outbound), so in this posture you do **not** need to split-tunnel the Sotto app.

**Security posture.** The exposed surface is a single UDP port speaking QUIC with TLS 1.3, where the peer's identity is its ed25519 key. The NodeId allowlist (5.2) still runs on every inbound connection and drops any peer that is not paired **before any data flows**; no application logic, orchestrator traffic, or tool is reachable pre-authorization. There is no password or token to brute-force; the credential is a 256-bit keypair. This is the same shape as exposing a WireGuard endpoint: one key-authenticated UDP port that silently drops everyone else, a materially smaller risk class than exposing an HTTP service.

The honest tradeoff versus the default:

- **You give up "unscannable."** The port is discoverable and can be probed or flooded (QUIC's address validation limits amplification, but a home uplink can still be pushed on). The default relay posture has nothing inbound to find.
- **You give up one layer of defense in depth.** If a pre-authentication bug ever landed in the QUIC/TLS/iroh stack, an exposed port is remotely reachable, whereas an outbound-only Mac is not. The stack is memory-safe Rust in mature libraries, so this is low-probability, but this is the box with tool access, so treat it seriously.

**Hardening (required if you choose this posture).**

- Firewall default-deny; allow inbound only the one iroh UDP port, and rate-limit it.
- Keep the sidecar (iroh/quinn/rustls) patched and watch their advisories; a pre-auth CVE there is the one real remote risk.
- Run the sidecar as a low-privilege, sandboxed service user so a hypothetical compromise does not own the box.
- Keep Sotto on its own key-gated port. Do not place it behind a shared HTTP reverse proxy; if you expose other home services, isolate them (their own host or VM, their own auth) so a web-app compromise cannot pivot to the assistant.
- Source-IP allowlisting is not practical here: the phone egresses through rotating carrier or VPN addresses.

**Choosing between the two.** Prefer the **default relay posture** for the smallest attack surface, with a self-hosted relay (6.2) on the fallback path and, if you run a commercial VPN, split tunneling for the direct path (7). Prefer the **directly-reachable posture** for zero third parties even on the fallback, deterministic latency, or when you already run public home services; accept the one allowlist-gated port and harden as above. Both postures keep the identical authentication model: every connection is gated by the NodeId allowlist, so "reachable" never means "trusted."

## 7. Disposition of the old mandatory-Mullvad anonymizing exit

**Recommendation: dropped from the link, reclassified as a separate optional user choice. Stated explicitly so no implementer reintroduces it as a transport dependency.**

The earlier design treated a mandatory Mullvad (or equivalent) anonymizing exit as part of reaching the Mac. That coupling is removed:

1. **It is not needed for privacy of the Sotto link.** The iroh connection is already end-to-end encrypted and authenticated to a specific public key, and the relay only ever forwards ciphertext. Reaching your own home does not require anonymizing who you are to your own devices.
2. **It conflicts with the app-level transport.** iroh runs inside the app over QUIC and consumes no system VPN slot. Forcing a system-wide anonymizing VPN would fight Android's single-VPN-slot model and add a hard dependency the self-host story should not carry.
3. **It is orthogonal.** Anonymizing your *general* internet traffic is a legitimate user preference, but it is about the rest of your browsing, not about the Sotto link. Users who want it run whatever commercial VPN they like and, for the most direct Sotto path, exclude the Sotto app via split tunneling. Users who do not want it lose nothing in Sotto's security posture.

So: no VPN is required, none is bundled, and none is assumed by the transport. The link's confidentiality, integrity, and authenticity come entirely from iroh's QUIC/TLS plus the NodeId allowlist. Any anonymizing exit is a user-side, out-of-band, optional decision and must not appear as a dependency, default, or assumption in transport code.

## 8. Wire shapes: worked transcripts

### 8.1 Listener pairing (Mac side), control channel

```text
C: {"id":"1","method":"hello","params":{"client":"mac-app","client_version":"0.1.0","protocol_min":1,"protocol_max":1}}
S: {"id":"1","ok":true,"result":{"protocol_version":1,"role":"listen","node_id":"d75a...e0","sidecar_version":"0.1.0","tcp_port":0}}
C: {"id":"2","method":"pair.offer","params":{"label":"Pixel 8 (work)"}}
S: {"id":"2","ok":true,"result":{"ticket":"nodeac4h2...z2","window_s":120,"nonce":"b3f1...9a"}}
S: {"event":"pairing.sas","data":{"digits":"418 209","peer_node_id":"a91c...7f"}}
C: {"id":"3","method":"pair.confirm","params":{"match":true}}
S: {"id":"3","ok":true,"result":{"trusted_node_id":"a91c...7f"}}
```

### 8.2 Dialer pairing (phone side), control channel

```text
C: {"id":"1","method":"hello","params":{"client":"android-app","client_version":"0.3.1","protocol_min":1,"protocol_max":1}}
S: {"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial","node_id":"a91c...7f","sidecar_version":"0.1.0","tcp_port":45123}}
C: {"id":"2","method":"pair.accept","params":{"ticket":"nodeac4h2...z2"}}
S: {"event":"pairing.sas","data":{"digits":"418 209","peer_node_id":"d75a...e0"}}
S: {"id":"2","ok":true,"result":{"sas":"418 209","peer_node_id":"d75a...e0"}}
C: {"id":"3","method":"pair.confirm","params":{"match":true}}
S: {"id":"3","ok":true,"result":{"trusted_node_id":"d75a...e0"}}
```

### 8.3 Opening a data tunnel (phone side)

```text
C: {"id":"4","method":"tunnel.open","params":{"node_id":"d75a...e0","alpn":"sotto/data/1"}}
S: {"id":"4","ok":true,"result":{"direct":false,"relay_url":"https://relay.sotto.example"}}
   <this socket connection now becomes raw passthrough; no more JSON>
C: GET /health HTTP/1.1\r\nHost: sotto\r\n\r\n
S: HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{"status":"ok","version":"0.1.0"}
```

A streamed completion rides the same raw tunnel; the SSE bytes pass through untouched:

```text
C: POST /v1/chat/completions HTTP/1.1\r\nContent-Type: application/json\r\n\r\n{"model":"gemma-...","messages":[...],"stream":true}
S: HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n
S: data: {"id":"chatcmpl-...","object":"chat.completion.chunk","choices":[{"delta":{"content":"Hi"}}]}\n\n
S: data: {"id":"chatcmpl-...","object":"chat.completion.chunk","choices":[{"delta":{"content":" there"}}]}\n\n
S: data: [DONE]\n\n
```

The sidecar neither parses nor reframes this; SSE `data:` lines and the `[DONE]` sentinel are the orchestrator/app contract.

### 8.4 Revocation

```text
C: {"id":"9","method":"trust.revoke","params":{"node_id":"a91c...7f"}}
S: {"id":"9","ok":true,"result":{"revoked_node_id":"a91c...7f","torn_down":1}}
```

`torn_down` reports how many live connections from that peer were dropped as part of the call.

### 8.5 Device management (mac-app Devices pane)

```text
C: {"id":"10","method":"trust.list","params":{}}
S: {"id":"10","ok":true,"result":{"peers":[
     {"node_id":"a91c...7f","label":"Pixel 8 (work)","role":"dialer","added_at":1782931200,
      "added_via":"pair-sas-v1","revoked":false,"revoked_at":null,"last_seen":1782934800}]}}
C: {"id":"11","method":"trust.rename","params":{"node_id":"a91c...7f","label":"Work phone"}}
S: {"id":"11","ok":true,"result":{"node_id":"a91c...7f","label":"Work phone"}}
```

`trust.list` returns trusted peers only; revoked entries stay in the file for the audit trail and are not listed (5.3). `last_seen` is absent or null for a peer that has never connected (5.5).

### 8.6 A sync stream (both sides)

Phone, on its own sidecar:

```text
C: {"id":"12","method":"tunnel.open","params":{"node_id":"d75a...e0","alpn":"sotto/sync/1"}}
S: {"id":"12","ok":true,"result":{"direct":true,"relay_url":null}}
   <raw passthrough; the phone writes its length-prefixed hello first>
```

Mac, on its sidecar (the orchestrator's sync acceptor):

```text
C: {"id":"7","method":"control.attach","params":{"alpn":"sotto/sync/1"}}
   <no answer until an admitted phone stream has written its first bytes>
S: {"id":"7","ok":true,"result":{"node_id":"a91c...7f","direct":true,"alpn":"sotto/sync/1"}}
   <raw passthrough; the hello arrives verbatim, framed as sync.md 2.1>
```

An unpaired or revoked phone gets `peer_not_allowed` or `peer_revoked` on its `tunnel.open` and the waiting attach receives nothing. `trust.revoke` on the Mac closes a live sync stream and both local sockets see it end.

## 9. Connectivity smoke test

The Phase 0 exit criterion ("phone and Mac dialing each other by public key over a direct encrypted link, with relay fallback, reaching a test service from anywhere"). The smoke test is the executable form of that criterion and is the gate for the transport milestone.

### 9.1 Definition

A test harness (`sotto-sidecar smoke` subcommand plus a CI script) that, given two sidecars:

1. **Identity.** Start both sidecars cold. Assert each generates and persists a NodeId, and that a restart yields the **same** NodeId (persistence works).
2. **Pairing.** Drive `pair.offer` / `pair.accept`, assert both ends derive **identical** SAS digits, `pair.confirm` on both, and assert each trust store now contains the other's NodeId.
3. **Allowlist enforcement (negative).** A third, unpaired sidecar attempts `tunnel.open` to the listener. Assert the listener rejects it (`peer_not_allowed`) and emits no `tunnel.accepted`. The same sidecar dialing `sotto/sync/1` is rejected the same way, and a `control.attach {"alpn": "sotto/sync/1"}` consumer waiting on the listener receives zero bytes.
4. **Tunnel + reach a test service.** The listener bridges to a trivial loopback HTTP service exposing `/health`. The dialer opens a tunnel and issues `GET /health`; assert it receives `{"status":"ok",...}` byte-for-byte.
5. **Streaming passthrough.** The dialer requests an SSE response from the test service; assert at least two `data:` chunks and a terminating `data: [DONE]` arrive in order, proving the raw tunnel does not buffer or reframe SSE.
6. **Relay fallback.** Run the pair with direct paths blocked (firewall the LAN range, or `relay.mode` forcing relay) and assert the tunnel still completes via the relay, with `peer.connected.direct = false`.
7. **Direct upgrade.** Run on a shared LAN and assert `peer.connected.direct = true` within a bounded settle time, proving hole punching works when possible.
8. **Revocation.** With a live tunnel open and a live sync stream attached (one frame crosses each way first), call `trust.revoke` on the listener; assert both are torn down (`torn_down >= 2`), the sync consumer sees the stream end, and the next `tunnel.open` on either ALPN returns `peer_revoked`.

### 9.2 Pass criteria and CI shape

- Steps 1 through 5 and 8 run in CI on a single host with two sidecar processes and a loopback test service; they are deterministic and required to be green.
- Steps 6 and 7 (relay vs direct) run against a self-hosted `iroh-relay` started by the harness; step 7 is best-effort in CI environments that cannot hole-punch and is marked `xfail-allowed` there but required in the manual/staging run.
- The smoke test is the milestone's checkpoint gate: each transport issue PRs into the `phase-0` integration branch and auto-merges on a green gate that includes this smoke test; one final PR merges `phase-0` to `main`.

## 10. Constants and defaults (single source)

| Name | Value | Where |
| --- | --- | --- |
| Protocol version | `1` | control `hello` |
| Data ALPN | `sotto/data/1` | iroh connect/accept |
| Pairing ALPN | `sotto/pair/1` | iroh connect/accept |
| App-control ALPN | `sotto/ctrl/1` | iroh connect/accept (tool-dispatch stream, tools.md section 3) |
| Sync ALPN | `sotto/sync/1` | iroh connect/accept (replication stream, sync.md section 2); handed out by `control.attach {"alpn": "sotto/sync/1"}` |
| App-stream setup deadline | 10000 ms | `connect.ctrl_stream_deadline_ms` (ctrl and sync) |
| Unknown-ALPN close | code `4`, reason `unknown_alpn` | listener ALPN router (2.6) |
| SAS HKDF label | `sotto-pair-sas-v1` | SAS derivation (4.3) |
| SAS length | 6 decimal digits | SAS derivation |
| Pairing window | 120 s | `pair.offer` |
| Dial timeout | 10000 ms | `connect.dial_timeout_ms` |
| Max control frame | 1 MiB | control channel |
| Socket mode | `0600` | local socket and state files |
| iroh target version | 1.0.x (pinned) | `Cargo.toml` |

## 11. Out of scope here (pointers)

- The orchestrator HTTP/SSE surface, model tags, and the ChatStore SQLite/Postgres contract live in their own specs. Note that **model tags (Gemma 4, Parakeet) are not yet verified as real pullable tags**; acquiring and verifying them is a human task and must not be assumed by transport code.
- Audio framing for the voice loop is defined by the voice spec; for the transport it is just bytes on `sotto/data/1`.
- The choice of any anonymizing VPN for general browsing is a user decision and explicitly not a transport dependency (section 7).

## 12. Implementation status

The sidecar crate lives at `sidecar/` (`sotto-sidecar`). The first landing
(`feat/iroh-sidecar-daemon`) implements the base that the rest of Phase 0 builds on:

- **Done:** node identity with file-backed key persistence (3.1, 3.2 on Linux and in
  containers); the `listen` / `dial` process model (2.1); the NDJSON control socket
  with framing, `hello`, `node.info`, `status`, `trust.list`, `trust.rename`,
  `trust.revoke`, and the
  `tunnel.open` raw-passthrough upgrade (2.2 to 2.6); the trust-store allowlist and
  accept-time enforcement that drops unknown and revoked peers before any data flows
  (5.1, 5.2); immediate teardown of live connections on `trust.revoke`, which closes
  every live connection from the revoked peer and reports the real `torn_down` count
  (5.3); peer relabelling and the admitted-connection `last_seen` stamp the mac-app's
  Devices pane reads (5.5); relay configuration (`default` / `custom` / `disabled`) including a
  self-hostable relay URL (6.2); and the loopback round-trip plus negative-allowlist
  integration tests that run in CI with the relay disabled and no external network
  (9.1 steps 1, 3, 4).
- **Also done:** the QR plus SAS pairing handshake (section 4), with the `pair.*`
  methods and the `pairing.sas` event; and the packaged smoke gate itself, the
  `sotto-sidecar smoke` subcommand plus `scripts/sidecar-smoke.sh` (9.1). The
  subcommand spawns real listener, dialer, and intruder processes against a loopback
  test service and reports every step of 9.1; `cargo test` runs it, and the `Sidecar
  (Rust)` CI job runs the script. Steps 1 to 5 and 8 are required green; step 7
  reports `xfail` rather than failing unless `--require-direct` is passed.
- **Also done:** the listener serves `sotto/sync/1` behind the same admission as
  `sotto/ctrl/1` (2.6), with per-plane queues and `control.attach {alpn}`; the ALPN
  router is exhaustive and closes an unrouted ALPN with `unknown_alpn`; and an attach
  whose local client hangs up stops waiting without taking a stream. The
  orchestrator's sync acceptor keeps one such attach pending and serves every stream
  it yields (sync.md section 14).
- **Deferred:** the dialer half of the `peer.connected` / `peer.disconnected` events
  (2.6). Only the listener emits `peer.connected`, once per accepted connection, and
  `peer.disconnected` is emitted by neither role, so a dialer learns nothing about its
  own link from them; the note in 2.6 records what a client does in the meantime and
  the peer-liveness semantics the dialer half should land with. Also deferred: macOS
  Keychain and Android Keystore key storage (3.2), which the
  cross-platform crate replaces with a `0600` key file for now; and step 6 (relay
  fallback), which the harness runs only when handed a relay URL (`--relay-url`,
  `SOTTO_IROH_RELAY_URL`) because it cannot start an `iroh-relay` itself. Standing one
  up in CI, and the two-host run that makes step 7 required and step 6's
  `direct = false` assertion meaningful, ride with the cellular field test (#14, #93).
  When code and this section disagree, update one of them in the same PR.

