// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! SOTTO iroh transport sidecar.
//!
//! One Rust daemon owns the iroh endpoint and exposes a local socket so the
//! Python orchestrator, the Kotlin app, and the Swift mac-app all speak one
//! transport implementation. See docs/specs/transport.md for the full contract.

pub mod config;
pub mod control;
pub mod error;
pub mod identity;
pub mod launch;
pub mod node;
pub mod pair;
pub mod protocol;
pub mod trust;

/// The running sidecar version, from Cargo.
pub const SIDECAR_VERSION: &str = env!("CARGO_PKG_VERSION");

/// ALPN for the opaque data plane (transport spec section 10).
pub const DATA_ALPN: &[u8] = b"sotto/data/1";

/// ALPN for the pairing handshake (transport spec section 10). A node only runs
/// the pairing protocol while an offer is open; there is no standing pairing
/// listener to attack.
pub const PAIR_ALPN: &[u8] = b"sotto/pair/1";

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
