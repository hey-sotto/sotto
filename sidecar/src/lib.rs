// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! SOTTO iroh transport sidecar.
//!
//! One Rust daemon owns the iroh endpoint and exposes a local socket so the
//! Python orchestrator, the Kotlin app, and the Swift mac-app all speak one
//! transport implementation. See docs/specs/transport.md for the full contract.

pub mod appctrl;
pub mod config;
pub mod control;
pub mod error;
pub mod identity;
pub mod launch;
pub mod node;
pub mod pair;
pub mod protocol;
pub mod routing;
pub mod smoke;
pub mod trust;

/// The Android JNI bridge, so the app can run the dial sidecar in-process (iroh on
/// Android needs the app's JNI context; a standalone binary lacks it, transport
/// spec section 2.6).
#[cfg(target_os = "android")]
mod android;

/// The running sidecar version, from Cargo.
pub const SIDECAR_VERSION: &str = env!("CARGO_PKG_VERSION");

/// ALPN for the opaque data plane (transport spec section 10).
pub const DATA_ALPN: &[u8] = b"sotto/data/1";

/// ALPN for the pairing handshake (transport spec section 10). A node only runs
/// the pairing protocol while an offer is open; there is no standing pairing
/// listener to attack.
pub const PAIR_ALPN: &[u8] = b"sotto/pair/1";

/// ALPN for the app-level control message plane: the tool-dispatch stream that
/// carries `tool.invoke` / `tool.result` and the confirmation and cancel frames
/// between the orchestrator and the phone (tools.md section 3). It is distinct
/// from the opaque HTTP data plane ([`DATA_ALPN`]) so tool control never shares a
/// stream with chat traffic, and every inbound control connection is gated by the
/// same NodeId allowlist as the data plane.
pub const CTRL_ALPN: &[u8] = b"sotto/ctrl/1";

/// ALPN for the replication plane (sync.md section 2): the phone mirror and the
/// Mac's canonical store exchange change records over it. It is served exactly
/// like [`CTRL_ALPN`]: the same NodeId allowlist and revocation teardown gate every
/// inbound connection, the stream is handed to a local consumer through
/// `control.attach {"alpn": "sotto/sync/1"}`, and the bytes stay opaque (the
/// endpoints frame their own messages, 8 MiB maximum). It never reaches the HTTP
/// data bridge, and a sync stream is never handed to a control consumer.
pub const SYNC_ALPN: &[u8] = b"sotto/sync/1";

/// Run the dial-mode sidecar to completion, serving its control socket at
/// `socket` with state under `state_dir`. This is the library entry the CLI
/// (`main.rs`) and the Android JNI bridge share, so both drive identical dial
/// behavior: build the iroh endpoint as a dialer, then serve the control protocol.
pub async fn serve_dial(
    socket: std::path::PathBuf,
    state_dir: std::path::PathBuf,
) -> anyhow::Result<()> {
    use anyhow::Context as _;
    use std::sync::Arc;
    use tokio::sync::Mutex;

    let config = crate::config::Config::default();
    let resolved = crate::launch::LaunchInputs {
        state_dir,
        key_file: None,
        trust_store: None,
        alpn: None,
        bind_port: None,
        public_addrs: None,
    }
    .resolve()?;
    let secret_key = crate::identity::load_or_create_secret_key(&resolved.key_file)?;
    let trust = Arc::new(Mutex::new(crate::trust::TrustStore::load(
        &resolved.trust_file,
    )?));
    // The dialer never bridges to a backend; the address is unused for the dial role.
    let backend = std::net::SocketAddr::from(([127, 0, 0, 1], 8000));
    let sidecar = crate::node::Sidecar::build(
        crate::node::Role::Dial,
        secret_key,
        config,
        trust,
        backend,
        resolved.bind_addr,
        resolved.alpn,
        resolved.public_addrs,
    )
    .await
    .context("building iroh endpoint")?;
    tracing::info!(node_id = %sidecar.node_id(), "dial sidecar serving");
    crate::control::serve(socket, sidecar).await
}

/// Best-effort `fsync` of a directory so a rename into it is durable across a
/// crash. Failures are logged and ignored: not every filesystem supports
/// directory sync, and the atomic rename still holds regardless.
pub(crate) fn fsync_dir(dir: &std::path::Path) {
    if let Ok(handle) = std::fs::File::open(dir) {
        if let Err(e) = handle.sync_all() {
            tracing::debug!(dir = %dir.display(), error = %e, "directory fsync skipped");
        }
    }
}
