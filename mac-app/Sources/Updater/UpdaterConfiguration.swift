// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Where this build looks for updates, and the key that makes one trustworthy.
///
/// Both values are stamped into `Info.plist` at package time (`SOTTOUpdateFeedURL`,
/// `SOTTOUpdatePublicEDKey`), never checked into the repository and never defaulted: a
/// build with no feed simply has no updater, which is the right answer for a locally
/// built `make package` bundle and for anyone self-hosting their own releases. Nothing
/// in Sotto phones anywhere until this is configured *and* the user leaves automatic
/// checks on.
public struct UpdaterConfiguration: Sendable, Equatable {
    /// The `Info.plist` key holding the appcast URL.
    public static let feedURLKey = "SOTTOUpdateFeedURL"
    /// The `Info.plist` key holding the base64 Ed25519 public key.
    public static let publicKeyKey = "SOTTOUpdatePublicEDKey"

    /// The HTTPS appcast URL.
    public let feedURL: URL
    /// The base64 raw Ed25519 public key releases are signed with.
    public let publicKey: String

    /// Reads the configuration from a bundle's info dictionary, or nil when this build
    /// carries no usable one.
    ///
    /// Rejects a plaintext feed URL and a key that is not a Curve25519 public key, so a
    /// misconfigured build has no updater instead of a broken one.
    ///
    /// Arguments:
    ///     infoDictionary: The bundle's `Info.plist` contents.
    public init?(infoDictionary: [String: Any]) {
        let feed = (infoDictionary[Self.feedURLKey] as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let key = (infoDictionary[Self.publicKeyKey] as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !feed.isEmpty, !key.isEmpty,
              let url = URL(string: feed),
              url.scheme?.lowercased() == "https",
              url.host?.isEmpty == false,
              UpdateSignature.publicKey(fromBase64: key) != nil
        else {
            return nil
        }
        feedURL = url
        publicKey = key
    }

    /// Creates a configuration directly, for tests and previews.
    ///
    /// Arguments:
    ///     feedURL: The HTTPS appcast URL.
    ///     publicKey: The base64 raw Ed25519 public key.
    public init(feedURL: URL, publicKey: String) {
        self.feedURL = feedURL
        self.publicKey = publicKey
    }
}
