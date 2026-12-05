# sotto bootstrap and connectivity smoke test

This is the operator entry point for the Phase 0 link. It takes you from two cold
machines (a Mac listener and a phone or second-host dialer) to a verified, trusted,
end-to-end-encrypted iroh tunnel, and then walks the connectivity smoke test that
proves the link is real.

Everything here follows the transport contract, [`specs/transport.md`](specs/transport.md)
(sections 2, 6, 9, and 10), and the test-tier rules in
[`specs/testing.md`](specs/testing.md) (sections 1 and 2). When this guide and the
spec disagree, the spec wins; fix the spec and mirror it here in the same change.

The autonomous end-to-end gate (issue #84) and the field test (issue #93) both point
back at this document as the human-readable narration of what they automate.

## 1. What you are standing up

Two trusted devices, one tunnel.

- The **Mac** runs the sidecar in **listen** mode. It binds an iroh endpoint, admits
  only allowlisted peers by public key (NodeId), and forwards their byte streams to
  the orchestrator's loopback HTTP server at `127.0.0.1:8000`. It never opens an
  internet-facing port.
- The **phone** (or a second host, for a bench test) runs the sidecar in **dial**
  mode. It dials the Mac by NodeId and exposes a local loopback proxy the app's HTTP
  client targets.

The data plane is deliberately dumb: once a peer is trusted and connected, the
sidecar tunnels opaque bytes (the orchestrator's OpenAI-compatible HTTP and SSE
traffic) over a single iroh QUIC connection. No application semantics live in the
transport.

## 2. Prerequisites

- The `sotto-sidecar` binary built from `sidecar/` (Rust, iroh 1.0.x pinned).
- The orchestrator running and reachable on the Mac at `127.0.0.1:8000` (bring it up
  with `server/orchestrator`; the sidecar only bridges to it, it does not start it).
- A writable state directory on each device for the node key and trust store.
- For off-LAN reachability, a relay the two peers agree on (see section 5). On a
  shared LAN you can start with relay disabled and rely on the direct path.

## 3. Cold start: the Mac listener

Pick a state directory and start the sidecar in listen mode. The `--socket` path is
the local control and data socket the mac-app, the orchestrator, and (during the
smoke test) the harness all connect to.

```bash
sotto-sidecar listen \
  --socket "$HOME/Library/Application Support/SOTTO/sidecar.sock" \
  --state-dir "$HOME/Library/Application Support/SOTTO" \
  --config "$HOME/Library/Application Support/SOTTO/sidecar.toml"
```

- **Default socket path (Mac):** `~/Library/Application Support/SOTTO/sidecar.sock`.
- **Default socket path (Linux/container):** `/run/sotto/sidecar.sock`.
- The socket and the on-disk state files are created with permissions `0600`, owned
  by the service user. The socket is the trust boundary: anything that can open it is
  already local and authorized.
- `--config` is optional; omit it to take the built-in defaults. The relay block in
  section 5 is the only part most operators change.

On first start the sidecar generates an ed25519 secret key and derives its NodeId
from the public key. On the Mac the secret lives in the macOS Keychain and the
`--state-dir` holds only non-secret state (the trust store and config). The identity
is stable for the life of the install; a restart yields the **same** NodeId, which is
exactly what smoke-test step 1 checks.

## 4. Cold start: the phone or second-host dialer

The dialer runs the same binary in `dial` mode. On Android it is embedded in the app
process and uses a loopback socket in the app's private directory; for a bench test
on a second host you can run it directly:

```bash
sotto-sidecar dial \
  --socket /run/sotto/sidecar.sock \
  --state-dir /var/lib/sotto \
  --config /etc/sotto/sidecar.toml
```

Like the listener, the dialer mints and persists its own NodeId on first start. It
does not need a public endpoint of any kind; it only ever dials out.

## 5. Relay configuration

The relay is a rendezvous and ciphertext-forwarding server. It helps two peers find
each other and hole-punch a direct path, and if that fails it forwards their already
encrypted QUIC packets. It never holds either node's secret key and cannot decrypt
traffic. Using a relay does not expose plaintext or identity, and it does not give
the Mac a public endpoint: the Mac always dials **out** to the relay and holds that
outbound connection open, so there is nothing inbound to port-forward or scan for.

Drop this block into your `--config` TOML. The keys match the contract exactly
(transport spec section 6.2):

```toml
[relay]
mode = "custom"                         # "default" | "custom" | "disabled"
url  = "https://relay.sotto.example"    # required when mode = "custom"

[connect]
dial_timeout_ms = 10000
prefer_direct = true                    # attempt and keep a direct path when available
```

Choosing `mode`:

- **`default`**: point at the community/free relay. Zero-config and safe as a starting
  point because it only ever sees ciphertext, but you do not control it.
- **`custom`**: point `url` at a relay you self-host (a single `iroh-relay` binary,
  optionally in the compose stack). This is the recommended configuration because the
  self-host story is the priority: out-of-the-box pairing and off-LAN connectivity
  work while the relay stays under your control.
- **`disabled`**: force direct-only (LAN or a manually reachable direct path).
  Off-LAN connectivity is then not guaranteed; choose this only if you accept that
  tradeoff.

`dial_timeout_ms` bounds a single connection attempt at `10000` ms. `prefer_direct`
keeps a hole-punched direct path when one is available and rides the relay otherwise.

## 6. Connectivity posture: relay (default) or directly-reachable (opt-in)

Section 5 configures the **default posture**: the Mac stays outbound-only. It dials
the relay, holds that connection open, and is never directly addressable from the
internet. That is the smallest attack surface and the right starting point for most
operators. Nothing below is required to have a working link.

Some operators prefer the opposite tradeoff, a **stable, directly reachable Mac**,
because it removes the relay from the path entirely (no third party even on the
fallback), gives deterministic low latency, and reuses reachability they may already
run for other self-hosted services. This is a first-class, supported option, not a
workaround. It is the posture of transport spec section 6.4; read that section for the
full security reasoning before you enable it.

### 6.1 How the two postures compare

| | Default (relay) | Directly-reachable |
| --- | --- | --- |
| Mac inbound port | none | one iroh UDP port |
| Third party on the path | relay (ciphertext only), fallback only | none |
| Latency | direct when hole punching succeeds, else relayed | direct, deterministic |
| Attack surface | nothing inbound to scan | one key-gated UDP port |
| Split-tunnel the app? | yes, to keep the direct path outside a client VPN (see `networking.md`) | no, the phone only makes outbound connections |

Both postures keep the identical authentication model. Every inbound connection is
gated by the NodeId allowlist (section 7, pairing), so "reachable" never means
"trusted": an unpaired peer is dropped before any data flows.

### 6.2 Standing up the directly-reachable posture

1. **Give the Mac a stable public address.** Either a real public IP, or dynamic DNS
   pointed at your home IP. Forward **only** the iroh UDP port to the Mac. Pin that
   port by setting `SOTTO_IROH_BIND_PORT` to a fixed value (not `0`, which is
   ephemeral) so the forwarded port stays stable across restarts. Some commercial
   VPNs (including Proton VPN) offer port forwarding on their P2P servers, which works
   but hands you a rotating port.
2. **Advertise it.** Set `SOTTO_IROH_PUBLIC_ADDRS` to a comma-separated list of the
   `host:port` addresses at which the Mac is reachable. The sidecar adds them to the
   `direct_addresses` it advertises in `node.info` and the pairing ticket, alongside
   the local addresses it already discovers. An IP literal is used as-is; a
   dynamic-DNS name is resolved to its current address when the sidecar starts, so
   restart the sidecar after your public IP changes. Empty (the default) keeps the
   outbound-only posture unchanged.
3. **Pin it on the dialer.** The phone stores the Mac's `NodeAddr` (its `NodeId` plus
   that direct address) from pairing and dials it straight, with no relay rendezvous.
   In `dial` mode the sidecar honors the pinned `NodeAddr` passed to `tunnel.open`;
   the Android app supplies it from the paired record.
4. **Optionally drop the relay.** Set `relay.mode = "disabled"` for a strictly
   relay-free link, or leave a relay configured as a backup path.

```bash
# Mac listener, directly reachable at a fixed public address and UDP port.
SOTTO_IROH_BIND_PORT=4433 \
SOTTO_IROH_PUBLIC_ADDRS="home.example.com:4433" \
sotto-sidecar listen \
  --socket "$HOME/Library/Application Support/SOTTO/sidecar.sock" \
  --state-dir "$HOME/Library/Application Support/SOTTO" \
  --config "$HOME/Library/Application Support/SOTTO/sidecar.toml"
```

```toml
# sidecar.toml for a strictly relay-free link (optional; a relay backup is fine too).
[relay]
mode = "disabled"
```

Because one side (the Mac) is now publicly reachable, no hole punching and no relay
rendezvous are needed: the phone simply makes an outbound connection to the Mac's
address. That works from cellular CGNAT and from inside a client-side commercial VPN
(the phone's traffic is outbound), so in this posture you do **not** need to
split-tunnel the sotto app.

### 6.3 The security tradeoff

The exposed surface is a single UDP port speaking QUIC with TLS 1.3, where the peer's
identity is its ed25519 key. The NodeId allowlist still runs on every inbound
connection and drops any peer that is not paired before any data flows; no
application logic, orchestrator traffic, or tool is reachable pre-authorization. There
is no password or token to brute-force; the credential is a 256-bit keypair. This is
the same shape as exposing a WireGuard endpoint: one key-authenticated UDP port that
silently drops everyone else. Still, be honest about what you give up versus the
default:

- **You give up "unscannable."** The port is discoverable and can be probed or
  flooded. The default relay posture has nothing inbound to find.
- **You give up one layer of defense in depth.** If a pre-authentication bug ever
  landed in the QUIC/TLS/iroh stack, an exposed port is remotely reachable, whereas an
  outbound-only Mac is not. The stack is memory-safe Rust in mature libraries, so this
  is low-probability, but this is the box with tool access, so treat it seriously.

### 6.4 Required hardening (if you choose this posture)

- Firewall default-deny; allow inbound only the one iroh UDP port, and rate-limit it.
- Keep the sidecar (iroh/quinn/rustls) patched and watch their advisories; a pre-auth
  CVE there is the one real remote risk.
- Run the sidecar as a low-privilege, sandboxed service user so a hypothetical
  compromise does not own the box.
- Keep sotto on its own key-gated port. Do not place it behind a shared HTTP reverse
  proxy; if you expose other home services, isolate them (their own host or VM, their
  own auth) so a web-app compromise cannot pivot to the assistant.
- Source-IP allowlisting is not practical here: the phone egresses through rotating
  carrier or VPN addresses.

Prefer the **default relay posture** for the smallest attack surface, with a
self-hosted relay (section 5) on the fallback path. Prefer the **directly-reachable
posture** for zero third parties even on the fallback, deterministic latency, or when
you already run public home services; accept the one allowlist-gated port and harden
as above.

## 7. Pairing

Pairing turns first contact into verified trust. The mac-app shows a QR code that
encodes the Mac's iroh ticket (reachability), and both devices then display an
identical 6-digit short-auth-string (SAS) derived from the pairing session's channel
binding. The human compares the two codes; a match proves no interposer sits in the
middle. Both sides confirm, and each writes the other's NodeId into its trust store.

The pairing window is single-use and open for `120` s; after one connection or on
expiry it closes. Pairing runs over its own ALPN, `sotto/pair/1`, distinct from the
data ALPN `sotto/data/1`, so there is no standing pairing listener to attack. On the
Mac (the listener) the trust store **is** the allowlist: a peer is admitted only if
its NodeId is present and not revoked.

## 8. Connectivity smoke test

This runbook is the executable form of the Phase 0 exit criterion: the phone and Mac
dialing each other by public key over a direct encrypted link, with relay fallback,
reaching a test service from anywhere. It enumerates the eight numbered steps of
transport spec section 9.1 and labels each with its tier from section 9.2.

Run it with two sidecars and a trivial loopback HTTP service exposing `/health`. In
CI the iroh hop is replaced by an in-process loopback stand-in
(`server/orchestrator/tests/test_golden_path_transport.py`); the real
two-real-sidecar slice lives in the Rust crate; the real-NAT and cellular slice is
`test:manual`/`test:hardware` and out of scope here.

Tier summary: steps 1 through 5 and step 8 are `test:ci` and are required to be
green. Step 6 (relay fallback) and step 7 (direct upgrade) are gated; step 7 is
best-effort in CI environments that cannot hole-punch and is marked `xfail-allowed`
there, but it is required in the manual/staging run.

### Step 1: Identity persistence (`test:ci`)

Start both sidecars cold. Assert each generates and persists a NodeId, then restart
each and assert it advertises the **same** NodeId. This proves the key persisted (the
Keychain on Mac, `<state-dir>/node.key` mode `0600` on Linux/container).

### Step 2: Pairing and SAS match (`test:ci`)

Drive `pair.offer` on the listener and `pair.accept` on the dialer. Assert both ends
derive **identical** SAS digits, call `pair.confirm` with `match: true` on both, and
assert each trust store now contains the other's NodeId.

### Step 3: Allowlist enforcement, negative (`test:ci`)

Bring up a third, unpaired sidecar and have it attempt `tunnel.open` to the listener.
Assert the listener rejects it with `peer_not_allowed` and emits no `tunnel.accepted`
event. The rejected peer must produce zero downstream orchestrator requests.

### Step 4: Tunnel and reach a test service (`test:ci`)

The listener bridges accepted tunnels to the loopback `/health` service. The dialer
opens a tunnel and issues `GET /health`; assert it receives `{"status":"ok",...}`
byte-for-byte over the raw tunnel.

### Step 5: Streaming passthrough (`test:ci`)

Have the dialer request an SSE response from the test service. Assert at least two
`data:` chunks and a terminating `data: [DONE]` arrive in order, proving the raw
tunnel neither buffers nor reframes SSE.

### Step 6: Relay fallback (gated, `test:manual`/staging)

Run the pair with direct paths blocked (firewall the LAN range, or set `relay.mode`
to force the relay). Assert the tunnel still completes via the relay, with the
`peer.connected` event reporting `direct = false`.

### Step 7: Direct upgrade (best-effort in CI, `xfail-allowed`; required in staging)

Run both peers on a shared LAN. Assert the `peer.connected` event reports
`direct = true` within a bounded settle time, proving hole punching works when it
can. In CI environments that cannot hole-punch this step is `xfail-allowed`; the
manual/staging run requires it to pass.

### Step 8: Revocation (`test:ci`)

With a live tunnel open, call `trust.revoke` on the listener for the dialer's NodeId.
Assert the live connection is torn down (`torn_down >= 1`) and that the next
`tunnel.open` from that peer returns `peer_revoked` (distinct from
`peer_not_allowed`).

## 9. Constants this guide quotes

These values come from the transport spec section 10 constants table, the single
source of truth. If the spec changes, change it there first and update this guide in
the same commit.

| Name | Value |
| --- | --- |
| Protocol version | `1` |
| Data ALPN | `sotto/data/1` |
| Pairing ALPN | `sotto/pair/1` |
| Pairing window | `120` s |
| Dial timeout | `10000` ms |
| Socket mode | `0600` |
| iroh target version | `1.0.x` (pinned) |

## 10. Where to go next

- The full transport and sidecar contract: [`specs/transport.md`](specs/transport.md).
- The test tiers and the autonomy boundary: [`specs/testing.md`](specs/testing.md).
- The automated Phase 0 golden path that mirrors steps 1 through 5 and 8:
  `server/orchestrator/tests/test_golden_path_transport.py`.
