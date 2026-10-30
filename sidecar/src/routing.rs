// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Inbound ALPN routing: which plane a connection belongs to, decided by its
//! negotiated ALPN alone (transport spec 2.6, 10).
//!
//! The listener's accept loop asks [`route_alpn`] where every inbound connection
//! goes. The match is exhaustive with no fall-through: an ALPN that names no
//! route is closed with `unknown_alpn`, never bridged to the backend.

use crate::{CTRL_ALPN, PAIR_ALPN, SYNC_ALPN};

/// The kind of app-level message stream a trusted peer opens to the listener.
///
/// Both kinds share one admission path (`Sidecar::handle_app_stream_incoming`:
/// allowlist and revocation check under the trust lock, `last_seen`, revocation
/// teardown, the uni-stream ack, the stream-setup deadline) and each has its own
/// queue and its own `control.attach` receiver, so a stream of one kind can never
/// be handed to a consumer of the other.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AppStreamKind {
    /// The app-control (tool dispatch) plane, [`CTRL_ALPN`].
    Ctrl,
    /// The replication plane, [`SYNC_ALPN`].
    Sync,
}

impl AppStreamKind {
    /// The ALPN this kind is served on.
    pub fn alpn(self) -> &'static [u8] {
        match self {
            AppStreamKind::Ctrl => CTRL_ALPN,
            AppStreamKind::Sync => SYNC_ALPN,
        }
    }

    /// The ALPN as the local socket spells it (`control.attach` params and result).
    pub fn as_str(self) -> &'static str {
        match self {
            AppStreamKind::Ctrl => "sotto/ctrl/1",
            AppStreamKind::Sync => "sotto/sync/1",
        }
    }

    /// The kind served on `alpn`, or `None` for any other ALPN.
    pub fn from_alpn(alpn: &str) -> Option<Self> {
        [AppStreamKind::Ctrl, AppStreamKind::Sync]
            .into_iter()
            .find(|kind| kind.as_str() == alpn)
    }
}

/// Where the listener sends an inbound connection, decided by its ALPN alone.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum AlpnRoute {
    /// The pairing handshake (only while an offer is open).
    Pair,
    /// A trust-gated app-level message stream handed to a local consumer.
    App(AppStreamKind),
    /// The trust-gated opaque HTTP data bridge to the backend.
    Data,
    /// Nothing serves it: closed with `unknown_alpn`, never bridged.
    Unknown,
}

/// Route an inbound connection by its negotiated ALPN.
///
/// The reserved ALPNs are matched before the configured data ALPN, and anything
/// that matches none of them is [`AlpnRoute::Unknown`]: there is no fall-through,
/// so a new advertised protocol cannot reach the backend's port by accident.
pub(crate) fn route_alpn(alpn: &[u8], data_alpn: &[u8]) -> AlpnRoute {
    match alpn {
        a if a == PAIR_ALPN => AlpnRoute::Pair,
        a if a == CTRL_ALPN => AlpnRoute::App(AppStreamKind::Ctrl),
        a if a == SYNC_ALPN => AlpnRoute::App(AppStreamKind::Sync),
        a if a == data_alpn => AlpnRoute::Data,
        _ => AlpnRoute::Unknown,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::DATA_ALPN;

    #[test]
    fn route_alpn_is_exhaustive_with_no_fall_through_to_the_bridge() {
        assert_eq!(route_alpn(PAIR_ALPN, DATA_ALPN), AlpnRoute::Pair);
        assert_eq!(
            route_alpn(CTRL_ALPN, DATA_ALPN),
            AlpnRoute::App(AppStreamKind::Ctrl)
        );
        assert_eq!(
            route_alpn(SYNC_ALPN, DATA_ALPN),
            AlpnRoute::App(AppStreamKind::Sync)
        );
        assert_eq!(route_alpn(DATA_ALPN, DATA_ALPN), AlpnRoute::Data);
        // A configured data ALPN routes to the bridge, the default one then does not.
        assert_eq!(
            route_alpn(b"sotto/data/2", b"sotto/data/2"),
            AlpnRoute::Data
        );
        assert_eq!(route_alpn(DATA_ALPN, b"sotto/data/2"), AlpnRoute::Unknown);
        // Anything else is closed, never bridged.
        for alpn in [&b"sotto/bogus/1"[..], b"", b"sotto/sync/2", b"h3"] {
            assert_eq!(route_alpn(alpn, DATA_ALPN), AlpnRoute::Unknown);
        }
    }

    #[test]
    fn app_stream_kinds_round_trip_their_alpn() {
        for kind in [AppStreamKind::Ctrl, AppStreamKind::Sync] {
            assert_eq!(kind.as_str().as_bytes(), kind.alpn());
            assert_eq!(AppStreamKind::from_alpn(kind.as_str()), Some(kind));
        }
        assert_eq!(AppStreamKind::from_alpn("sotto/data/1"), None);
        assert_eq!(AppStreamKind::from_alpn("sotto/pair/1"), None);
        assert_eq!(AppStreamKind::from_alpn(""), None);
    }
}
