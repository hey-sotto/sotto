// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Closed set of machine error codes for the control protocol.
//!
//! Clients switch on the stable `code` string, never on the human `message`.
//! See docs/specs/transport.md section 2.4 for the canonical table.

use std::fmt;

/// A control-protocol error: a machine `code` plus human-readable `message`.
#[derive(Debug, Clone)]
pub struct ControlError {
    code: Code,
    message: String,
}

impl ControlError {
    /// Build a control error from a code and message.
    pub fn new(code: Code, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }

    /// The stable machine code clients switch on.
    pub fn code(&self) -> Code {
        self.code
    }

    /// The human-readable message (for logs and humans, never matched on).
    pub fn message(&self) -> &str {
        &self.message
    }
}

impl fmt::Display for ControlError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code.as_str(), self.message)
    }
}

impl std::error::Error for ControlError {}

/// The closed set of machine error codes (transport spec 2.4).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Code {
    /// Method not recognized.
    UnknownMethod,
    /// Params missing or malformed.
    BadParams,
    /// No trusted peer for the requested operation.
    NotPaired,
    /// Remote NodeId is not on the allowlist (listener side).
    PeerNotAllowed,
    /// Remote NodeId was explicitly revoked.
    PeerRevoked,
    /// Could not establish a connection (includes no route).
    DialFailed,
    /// Connection attempt exceeded its deadline.
    DialTimeout,
    /// A pairing offer or window elapsed.
    PairingExpired,
    /// The short-auth-string did not match on both sides.
    PairingMismatch,
    /// A pairing session is already active.
    AlreadyPairing,
    /// The data tunnel ended.
    TunnelClosed,
    /// Unexpected sidecar fault.
    Internal,
}

impl Code {
    /// The wire string for this code.
    pub fn as_str(self) -> &'static str {
        match self {
            Code::UnknownMethod => "unknown_method",
            Code::BadParams => "bad_params",
            Code::NotPaired => "not_paired",
            Code::PeerNotAllowed => "peer_not_allowed",
            Code::PeerRevoked => "peer_revoked",
            Code::DialFailed => "dial_failed",
            Code::DialTimeout => "dial_timeout",
            Code::PairingExpired => "pairing_expired",
            Code::PairingMismatch => "pairing_mismatch",
            Code::AlreadyPairing => "already_pairing",
            Code::TunnelClosed => "tunnel_closed",
            Code::Internal => "internal",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codes_render_their_wire_strings() {
        assert_eq!(Code::UnknownMethod.as_str(), "unknown_method");
        assert_eq!(Code::PeerNotAllowed.as_str(), "peer_not_allowed");
        assert_eq!(Code::PeerRevoked.as_str(), "peer_revoked");
        assert_eq!(Code::DialTimeout.as_str(), "dial_timeout");
        assert_eq!(Code::TunnelClosed.as_str(), "tunnel_closed");
    }

    #[test]
    fn display_joins_code_and_message() {
        let err = ControlError::new(Code::BadParams, "missing node_id");
        assert_eq!(err.to_string(), "bad_params: missing node_id");
        assert_eq!(err.code(), Code::BadParams);
        assert_eq!(err.message(), "missing node_id");
    }
}
