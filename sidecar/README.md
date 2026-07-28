# sotto-sidecar

The SOTTO iroh transport daemon. One Rust binary owns the iroh endpoint and the
node identity, and exposes a local control socket so the Python orchestrator, the
Kotlin app, and the Swift mac-app all speak one transport implementation rather
than per-language FFI.

The wire contract is [`docs/specs/transport.md`](../docs/specs/transport.md).
Section 12 there tracks what this crate implements versus what later Phase 0 issues
add (pairing, Keychain storage, live revocation teardown, relay smoke steps).

## Run

```bash
# Home node: accept authenticated peers, bridge them to the orchestrator.
cargo run -- listen --socket /run/sotto/sidecar.sock --state-dir ./state

# Client node: dial a trusted peer by NodeId.
cargo run -- dial --socket ./sidecar.sock --state-dir ./state

# The packaged connectivity gate (transport spec section 9).
cargo run -- smoke
```

`listen` and `dial` take an optional `--config <toml>` (relay and connection
tuning) and the listener takes `--backend <addr>` for the TCP service it bridges
accepted tunnels to (default `127.0.0.1:8000`, the orchestrator).

## Gate

```bash
cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
```

The loopback integration test in `tests/loopback.rs` connects two sidecars by
public key with the relay disabled, so it runs in CI with no external network.

## Connectivity smoke gate

`sotto-sidecar smoke` is the executable form of the Phase 0 exit criterion
(transport spec 9.1). It spawns real listener, dialer, and intruder sidecar
processes on one host, bridges the listener to a loopback test service, and
reports the eight steps: identity persistence, SAS pairing, allowlist rejection,
a tunnelled `GET /health`, SSE passthrough, relay fallback, direct upgrade, and
revocation teardown. `cargo test` runs it through `tests/smoke.rs`; CI runs
[`scripts/sidecar-smoke.sh`](../scripts/sidecar-smoke.sh).

Steps 1 to 5 and 8 are required green. Step 6 needs a self-hosted relay
(`--relay-url`, or `SOTTO_IROH_RELAY_URL`) and is skipped without one; step 7
reports `xfail` rather than failing unless `--require-direct` is passed, since a
CI sandbox may not hole-punch. `--json` emits the machine-readable report.
