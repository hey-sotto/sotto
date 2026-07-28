// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Why an update could not be taken.
public enum UpdateError: Error, Equatable {
    /// The download's size is not the size the feed published.
    case lengthMismatch
    /// The download's bytes are not signed by the key in this bundle.
    case signatureMismatch
    /// The verified image could not be written to the staging directory.
    case cannotStage
}

/// The network half of the updater, as a seam.
///
/// A protocol rather than `URLSession` directly so the whole update path (fetch, verify,
/// stage, install) runs in the unit gate with no network and no signing key on disk.
public protocol UpdateTransport: Sendable {
    /// Fetches a small document, the appcast.
    ///
    /// Arguments:
    ///     url: The document URL.
    func data(from url: URL) async throws -> Data

    /// Downloads a release image, reporting progress from 0 to 1.
    ///
    /// Arguments:
    ///     url: The release URL.
    ///     expectedLength: The size the feed published, used to bound the transfer.
    ///     progress: Called as bytes arrive, with a fraction from 0 to 1.
    func download(
        from url: URL,
        expectedLength: Int64,
        progress: @escaping @Sendable (Double) -> Void
    ) async throws -> Data
}

/// Everything the Updates surface needs, from the check to the swap.
public protocol UpdateService: Sendable {
    /// The release to offer, or nil when the app is current.
    ///
    /// Arguments:
    ///     skipping: The version the user skipped, or nil.
    func check(skipping: AppVersion?) async throws -> AppcastItem?

    /// Downloads and verifies a release, returning the image on disk.
    ///
    /// Arguments:
    ///     item: The release to fetch.
    ///     progress: Called as bytes arrive, with a fraction from 0 to 1.
    func download(_ item: AppcastItem, progress: @escaping @Sendable (Double) -> Void) async throws -> URL

    /// Installs a verified image and arranges the relaunch.
    ///
    /// Arguments:
    ///     downloaded: The verified image returned by `download`.
    func install(_ downloaded: URL) async throws
}

/// The real updater: fetch the feed, pick a release, verify its signature, install it.
///
/// The order is the security property. Bytes are checked against the feed's published
/// length and then against the Ed25519 key compiled into this bundle *before* they are
/// written anywhere the installer looks at, so an unverified image never reaches disk
/// under a name the swap step would take.
public struct SottoUpdateService: UpdateService {
    private let configuration: UpdaterConfiguration
    private let currentVersion: AppVersion
    private let systemVersion: AppVersion
    private let transport: UpdateTransport
    private let installer: UpdateInstaller
    private let stagingDirectory: URL

    /// Creates the service.
    ///
    /// Arguments:
    ///     configuration: The feed URL and signing key from this bundle.
    ///     currentVersion: The running app's version.
    ///     systemVersion: The running macOS version.
    ///     transport: The network seam.
    ///     installer: The install seam.
    ///     stagingDirectory: Where verified images are written.
    public init(
        configuration: UpdaterConfiguration,
        currentVersion: AppVersion,
        systemVersion: AppVersion,
        transport: UpdateTransport,
        installer: UpdateInstaller,
        stagingDirectory: URL
    ) {
        self.configuration = configuration
        self.currentVersion = currentVersion
        self.systemVersion = systemVersion
        self.transport = transport
        self.installer = installer
        self.stagingDirectory = stagingDirectory
    }

    public func check(skipping: AppVersion?) async throws -> AppcastItem? {
        let feed = try await transport.data(from: configuration.feedURL)
        let items = try AppcastParser.parse(feed)
        return UpdateCheck.candidate(
            in: items,
            currentVersion: currentVersion,
            systemVersion: systemVersion,
            skipping: skipping
        )
    }

    public func download(
        _ item: AppcastItem,
        progress: @escaping @Sendable (Double) -> Void
    ) async throws -> URL {
        let bytes = try await transport.download(
            from: item.enclosureURL,
            expectedLength: item.length,
            progress: progress
        )
        guard Int64(bytes.count) == item.length else {
            throw UpdateError.lengthMismatch
        }
        guard UpdateSignature.isValid(item.signature, for: bytes, publicKey: configuration.publicKey) else {
            throw UpdateError.signatureMismatch
        }
        let file = stagingDirectory.appendingPathComponent(Self.stagedName(for: item))
        do {
            try FileManager.default.createDirectory(at: stagingDirectory, withIntermediateDirectories: true)
            try bytes.write(to: file, options: .atomic)
        } catch {
            throw UpdateError.cannotStage
        }
        return file
    }

    public func install(_ downloaded: URL) async throws {
        try await installer.install(downloaded)
    }

    /// The file name a verified image is staged under.
    ///
    /// Taken from the URL's last path component (never from feed text, which a feed
    /// author fully controls) and only when that is an ordinary file name: a component
    /// that could climb out of the staging directory falls back to a fixed name.
    ///
    /// Arguments:
    ///     item: The release being staged.
    static func stagedName(for item: AppcastItem) -> String {
        let name = item.enclosureURL.lastPathComponent
        let isOrdinary = !name.isEmpty
            && name != "."
            && name != ".."
            && !name.contains("/")
            && !name.contains("\0")
        return isOrdinary ? name : "update.dmg"
    }
}
