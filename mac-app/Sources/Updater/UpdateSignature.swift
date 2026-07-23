// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
import Foundation

/// Ed25519 verification of a downloaded release against the key in the running bundle.
///
/// This is the whole trust anchor of the update path. The feed and the disk image are
/// both fetched from a host Sotto does not control; what makes a release trustworthy is
/// that its bytes carry a signature from the private key the maintainer holds offline,
/// whose public half is compiled into the bundle at package time. The scheme (Ed25519
/// over the raw file bytes, base64 in `sparkle:edSignature`) is Sparkle's, so an
/// existing Sparkle signing setup produces feeds this accepts.
public enum UpdateSignature {
    /// Whether a base64 signature is a valid Ed25519 signature over `data`.
    ///
    /// Never throws and never traps: malformed base64, a key that is not 32 bytes, and a
    /// signature of the wrong length all mean "not verified", which is the only answer
    /// that matters at the call site.
    ///
    /// Arguments:
    ///     signature: The base64 Ed25519 signature from the appcast.
    ///     data: The downloaded bytes the signature covers.
    ///     publicKey: The base64 raw Curve25519 public key from the bundle.
    ///
    /// Returns: True when the signature verifies against the key.
    public static func isValid(_ signature: String, for data: Data, publicKey: String) -> Bool {
        guard let signatureBytes = Data(base64Encoded: signature, options: .ignoreUnknownCharacters),
              !signatureBytes.isEmpty,
              let key = Self.publicKey(fromBase64: publicKey)
        else {
            return false
        }
        return key.isValidSignature(signatureBytes, for: data)
    }

    /// Decodes a base64 raw Ed25519 public key, or nil when it is not one.
    ///
    /// Arguments:
    ///     base64: The base64 raw public key.
    static func publicKey(fromBase64 base64: String) -> Curve25519.Signing.PublicKey? {
        guard let raw = Data(base64Encoded: base64, options: .ignoreUnknownCharacters) else {
            return nil
        }
        return try? Curve25519.Signing.PublicKey(rawRepresentation: raw)
    }
}
