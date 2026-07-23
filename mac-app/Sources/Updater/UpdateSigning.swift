// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
import Foundation

/// Why a release could not be signed.
public enum SigningError: Error, Equatable {
    /// The private key is not a base64 32-byte Ed25519 key.
    case invalidPrivateKey
}

/// The release-signing half of the update mechanism, used by `sotto-package`.
///
/// Signing happens on the maintainer's machine, never in CI and never in this app: the
/// private key is the one secret that makes an update trustworthy, so it lives offline
/// and only its public half is ever stamped into a bundle. Keeping the code here rather
/// than reaching for `openssl` in shell means the bytes that get signed are exactly the
/// bytes `UpdateSignature` verifies.
public enum UpdateSigning {
    /// A fresh signing key pair, both halves base64-encoded.
    ///
    /// Returns: The private key (keep it offline) and the public key (stamp it into the
    ///     bundle with `package.sh`).
    public static func generateKeyPair() -> (privateKey: String, publicKey: String) {
        let key = Curve25519.Signing.PrivateKey()
        return (
            key.rawRepresentation.base64EncodedString(),
            key.publicKey.rawRepresentation.base64EncodedString()
        )
    }

    /// The public key a private key derives to.
    ///
    /// Any 32 bytes are a valid Ed25519 private key, so a maintainer who pastes the
    /// public half by mistake gets a perfectly good signature that no client accepts.
    /// Nothing can detect that from the key alone; reporting what it derives to lets the
    /// maintainer compare it against the key in the build before publishing.
    ///
    /// Arguments:
    ///     privateKey: The base64 raw Ed25519 private key.
    ///
    /// Returns: The matching base64 public key.
    ///
    /// Throws: `SigningError.invalidPrivateKey` when the key is not one.
    public static func publicKey(forPrivateKey privateKey: String) throws -> String {
        try key(from: privateKey).publicKey.rawRepresentation.base64EncodedString()
    }

    /// Signs a release's bytes.
    ///
    /// Arguments:
    ///     data: The release image's bytes.
    ///     privateKey: The base64 raw Ed25519 private key.
    ///
    /// Returns: The base64 signature for the feed's `sparkle:edSignature`.
    ///
    /// Throws: `SigningError.invalidPrivateKey` when the key is not one.
    public static func sign(_ data: Data, privateKey: String) throws -> String {
        try key(from: privateKey).signature(for: data).base64EncodedString()
    }

    /// The signing key from its base64 raw form.
    private static func key(from privateKey: String) throws -> Curve25519.Signing.PrivateKey {
        guard let raw = Data(base64Encoded: privateKey, options: .ignoreUnknownCharacters),
              let key = try? Curve25519.Signing.PrivateKey(rawRepresentation: raw)
        else {
            throw SigningError.invalidPrivateKey
        }
        return key
    }
}
