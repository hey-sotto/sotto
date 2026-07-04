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
```

Both subcommands take an optional `--config <toml>` (relay and connection tuning)
and the listener takes `--backend <addr>` for the TCP service it bridges accepted
tunnels to (default `127.0.0.1:8000`, the orchestrator).

## Gate

```bash
cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test
```

The loopback integration test in `tests/loopback.rs` connects two sidecars by
public key with the relay disabled, so it runs in CI with no external network.
