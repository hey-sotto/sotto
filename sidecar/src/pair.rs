// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Device pairing: the QR-ticket plus 6-digit short-auth-string (SAS) handshake
//! and its trust commitment.
//!
//! Two devices establish mutual trust by scanning a QR ticket and confirming a
//! SAS shown identically on both screens. The QR carries reachability; the SAS
//! authenticates the channel against a man-in-the-middle. After confirmation each
//! side records the other's NodeId in its trust store, and every later connection
//! is authenticated by NodeId alone. See docs/specs/transport.md section 4.
//!
//! This module holds the pieces that are pure or protocol-shaped: the SAS
//! derivation (4.3), the pairing ticket format, and the small wire framing the
//! two sidecars exchange over the pairing ALPN to agree on the outcome. The
//! endpoint plumbing that drives a live pairing lives in [`crate::node`].

use anyhow::{Context, Result};
use data_encoding::BASE32_NOPAD;
use hkdf::Hkdf;
use serde::{Deserialize, Serialize};
use sha2::Sha256;

/// TLS exporter label for the SAS keying material (transport spec 4.3 and 10).
pub const SAS_EXPORT_LABEL: &[u8] = b"sotto-pair-sas-v1";

/// The pairing-method tag written to the trust store (transport spec 5.1).
pub const PAIR_METHOD: &str = "pair-sas-v1";

/// Default pairing window in seconds (transport spec 4.4 and 10).
pub const DEFAULT_WINDOW_S: u64 = 120;

/// Length of the anti-replay nonce embedded in a pairing ticket (transport spec 4.4).
pub const NONCE_LEN: usize = 16;

/// Derive the 6-digit SAS from a pairing session's exported keying material.
///
/// The digits are bound to both device identities so an interposer cannot make
/// both ends show the same code without holding both sessions' secrets. The two
/// raw 32-byte NodeIds are concatenated in ascending byte order, so both ends
/// compute the same value regardless of which side calls this (transport spec
/// 4.3, step 2).
///
/// Arguments:
///     exported: The 32 bytes exported from the pairing TLS session under
///         [`SAS_EXPORT_LABEL`] with an empty context.
///     node_id_a: One peer's raw 32-byte NodeId.
///     node_id_b: The other peer's raw 32-byte NodeId.
///
/// Returns:
///     The SAS as a zero-padded 6-digit string grouped `NNN NNN`.
pub fn sas_digits(exported: &[u8], node_id_a: &[u8; 32], node_id_b: &[u8; 32]) -> String {
    let (lo, hi) = if node_id_a <= node_id_b {
        (node_id_a, node_id_b)
    } else {
        (node_id_b, node_id_a)
    };
    let mut info = Vec::with_capacity(64);
    info.extend_from_slice(lo);
    info.extend_from_slice(hi);

    let material = hkdf_sha256_32(exported, &info);
    let code = u32::from_be_bytes([material[0], material[1], material[2], material[3]]) % 1_000_000;
    let digits = format!("{code:06}");
    format!("{} {}", &digits[..3], &digits[3..])
}

/// HKDF-SHA256 (RFC 5869) with an empty salt, expanded to exactly 32 bytes.
///
/// A `None` salt defaults to HashLen zero bytes (RFC 5869 section 2.2), and since
/// the output length equals the hash length the expansion is a single block. This
/// is the audited RustCrypto implementation of the same construction the SAS
/// derivation depends on; keeping it here (rather than hand-rolling HMAC and the
/// expand block) removes the anti-interposer footgun of re-deriving the pad math.
fn hkdf_sha256_32(ikm: &[u8], info: &[u8]) -> [u8; 32] {
    let hk = Hkdf::<Sha256>::new(None, ikm);
    let mut okm = [0u8; 32];
    hk.expand(info, &mut okm)
        .expect("32 bytes is a valid HKDF-SHA256 output length");
    okm
}

/// A pairing ticket: everything a dialer needs to reach the offerer and prove it
/// holds the freshly issued offer.
///
/// The offerer's `node_id` and reachability hints let the dialer connect on the
/// pairing ALPN with no separate discovery step. The random `nonce` makes the
/// ticket single-use: the offerer remembers it and rejects any pairing
/// connection presenting a different or already-consumed nonce. `expires_at`
/// lets a dialer reject a stale ticket without a round trip (transport spec 4.4).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Ticket {
    /// The offerer's NodeId, lowercase hex.
    pub node_id: String,
    /// The offerer's relay URL, if one is configured.
    #[serde(default)]
    pub relay_url: Option<String>,
    /// Known direct socket addresses (hints, not requirements).
    #[serde(default)]
    pub direct_addresses: Vec<String>,
    /// The single-use anti-replay nonce, lowercase hex.
    pub nonce: String,
    /// Unix seconds after which the ticket is expired.
    pub expires_at: i64,
}

impl Ticket {
    /// Encode the ticket as a base32 (no padding) string suitable for a QR code.
    pub fn encode(&self) -> String {
        let json = serde_json::to_vec(self).expect("ticket serializes");
        BASE32_NOPAD.encode(&json)
    }

    /// Decode a base32 pairing ticket.
    pub fn decode(encoded: &str) -> Result<Self> {
        let bytes = BASE32_NOPAD
            .decode(encoded.trim().as_bytes())
            .context("ticket is not valid base32")?;
        serde_json::from_slice(&bytes).context("ticket payload is not a valid pairing ticket")
    }
}

/// The single byte each side sends the other over the pairing stream to report
/// its human's decision. Trust is committed only if both bytes are `CONFIRM`.
pub mod signal {
    /// The local human confirmed the SAS matched.
    pub const CONFIRM: u8 = 1;
    /// The local human rejected the SAS, or the session was cancelled.
    pub const REJECT: u8 = 0;
}

/// The single byte each side sends once it has read the peer's decision, before
/// either end closes the pairing connection.
///
/// Closing a QUIC connection can discard stream data the peer has received but
/// not yet read, so a side that closed as soon as it had the peer's decision
/// could destroy its own decision byte in flight and leave trust committed on one
/// side only. Neither side closes until it has sent this ack, so a close can only
/// ever drop the other end's *ack* read, which is harmless: by then both
/// decisions have crossed (transport spec 4.2).
pub mod ack {
    /// The peer's decision byte was received.
    pub const RECEIVED: u8 = 1;
}

/// The single gate byte the offerer sends the dialer once it has validated the
/// ticket nonce, telling the dialer whether the offer accepted its connection.
/// A dialer that reads [`NO`] (or a closed stream) treats the offer as expired.
pub mod gate {
    /// The nonce matched an open, unconsumed offer; pairing proceeds.
    pub const OK: u8 = 1;
    /// The offer was absent, expired, or already consumed.
    pub const NO: u8 = 0;
}

#[cfg(test)]
mod tests {
    use super::*;

    /// An independently computed vector (verified against Python `hmac`/`hashlib`):
    /// exported = 0x00..0x1f, node_id_a = 0xAA * 32, node_id_b = 0xBB * 32 yields
    /// the digits `472 841`.
    #[test]
    fn sas_matches_known_vector() {
        let exported: Vec<u8> = (0u8..32).collect();
        let a = [0xAAu8; 32];
        let b = [0xBBu8; 32];
        assert_eq!(sas_digits(&exported, &a, &b), "472 841");
    }

    #[test]
    fn sas_is_independent_of_node_id_order() {
        let exported: Vec<u8> = (0u8..32).collect();
        let a = [0x11u8; 32];
        let b = [0x22u8; 32];
        assert_eq!(sas_digits(&exported, &a, &b), sas_digits(&exported, &b, &a));
    }

    #[test]
    fn sas_is_six_grouped_digits() {
        let exported = [7u8; 32];
        let a = [1u8; 32];
        let b = [2u8; 32];
        let digits = sas_digits(&exported, &a, &b);
        assert_eq!(digits.len(), 7);
        assert_eq!(digits.as_bytes()[3], b' ');
        assert!(digits
            .bytes()
            .enumerate()
            .all(|(i, c)| i == 3 || c.is_ascii_digit()));
    }

    #[test]
    fn ticket_round_trips_through_base32() {
        let ticket = Ticket {
            node_id: "d75a3f".into(),
            relay_url: Some("https://relay.example".into()),
            direct_addresses: vec!["127.0.0.1:51820".into()],
            nonce: "b3f19a".into(),
            expires_at: 1_782_931_200,
        };
        let decoded = Ticket::decode(&ticket.encode()).unwrap();
        assert_eq!(decoded, ticket);
    }

    #[test]
    fn decoding_garbage_ticket_errors() {
        assert!(Ticket::decode("not-a-real-ticket!!").is_err());
    }
}
