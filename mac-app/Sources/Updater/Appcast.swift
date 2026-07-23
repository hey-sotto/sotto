// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One published release, as the update feed describes it.
///
/// The feed is untrusted input: it is fetched over the network from a host Sotto does
/// not control, so nothing here is believed until `signature` checks out against the
/// key compiled into the running bundle (see `UpdateSignature`). An item that cannot
/// carry that proof (no signature, no enclosure, a plaintext URL) never becomes an
/// `AppcastItem` at all, so an unverifiable release cannot even be offered.
public struct AppcastItem: Sendable, Equatable {
    /// The release version, from `sparkle:shortVersionString` or `sparkle:version`.
    public let version: AppVersion
    /// The item's `<title>`, or the version when the feed left the title out.
    public let title: String
    /// The HTTPS URL of the release disk image.
    public let enclosureURL: URL
    /// The disk image's size in bytes, checked before the signature.
    public let length: Int64
    /// The base64 Ed25519 signature over the disk image's bytes.
    public let signature: String
    /// The macOS floor this release needs, or nil when it declares none.
    public let minimumSystemVersion: AppVersion?
    /// A link to the full release notes, or nil.
    public let releaseNotesURL: URL?
    /// The short "what changed" text from `<description>`, or nil.
    public let summary: String?

    /// Creates an appcast item.
    ///
    /// Arguments:
    ///     version: The release version.
    ///     title: The item's title.
    ///     enclosureURL: The HTTPS URL of the disk image.
    ///     length: The disk image's size in bytes.
    ///     signature: The base64 Ed25519 signature over the disk image.
    ///     minimumSystemVersion: The macOS floor, or nil.
    ///     releaseNotesURL: The release-notes link, or nil.
    ///     summary: The short change description, or nil.
    public init(
        version: AppVersion,
        title: String,
        enclosureURL: URL,
        length: Int64,
        signature: String,
        minimumSystemVersion: AppVersion?,
        releaseNotesURL: URL?,
        summary: String?
    ) {
        self.version = version
        self.title = title
        self.enclosureURL = enclosureURL
        self.length = length
        self.signature = signature
        self.minimumSystemVersion = minimumSystemVersion
        self.releaseNotesURL = releaseNotesURL
        self.summary = summary
    }

    /// The largest release an item may claim, 4 GiB.
    ///
    /// A feed's `length` is untrusted and the downloader sizes its buffer from it, so
    /// there has to be a ceiling somewhere; 4 GiB is far above any Sotto disk image and
    /// far below a number that could hurt.
    public static let maximumLength: Int64 = 4 << 30

    /// Whether this release runs on a Mac at `systemVersion`.
    ///
    /// Arguments:
    ///     systemVersion: The running macOS version.
    public func runs(on systemVersion: AppVersion) -> Bool {
        guard let minimumSystemVersion else {
            return true
        }
        return minimumSystemVersion <= systemVersion
    }
}

/// A whole update feed: a channel title and its releases, newest first or not.
public struct Appcast: Sendable, Equatable {
    /// The channel title shown by feed readers.
    public let title: String
    /// The releases, in feed order.
    public let items: [AppcastItem]

    /// Creates an appcast.
    ///
    /// Arguments:
    ///     title: The channel title.
    ///     items: The releases, in feed order.
    public init(title: String, items: [AppcastItem]) {
        self.title = title
        self.items = items
    }

    /// Renders the feed as Sparkle-compatible RSS.
    ///
    /// The release flow publishes with the same code the app reads with (`sotto-package
    /// appcast`), so a published feed cannot drift into a shape the app rejects.
    ///
    /// Returns: The feed XML, terminated by a trailing newline.
    public func rss() -> String {
        var lines = [
            #"<?xml version="1.0" encoding="utf-8"?>"#,
            #"<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">"#,
            "  <channel>",
            "    <title>\(Self.escape(title))</title>",
        ]
        for item in items {
            lines.append("    <item>")
            lines.append("      <title>\(Self.escape(item.title))</title>")
            lines.append("      <sparkle:shortVersionString>\(item.version)</sparkle:shortVersionString>")
            lines.append("      <sparkle:version>\(item.version)</sparkle:version>")
            if let minimum = item.minimumSystemVersion {
                lines.append("      <sparkle:minimumSystemVersion>\(minimum)</sparkle:minimumSystemVersion>")
            }
            if let summary = item.summary {
                // A summary containing "]]>" would otherwise close the section early and
                // leave the whole feed malformed, which takes every release down with it.
                lines.append("      <description><![CDATA[\(Self.escapeCDATA(summary))]]></description>")
            }
            if let notes = item.releaseNotesURL {
                lines.append("      <sparkle:releaseNotesLink>\(Self.escape(notes.absoluteString))"
                    + "</sparkle:releaseNotesLink>")
            }
            lines.append(
                #"      <enclosure url="\#(Self.escape(item.enclosureURL.absoluteString))""#
                    + #" length="\#(item.length)" type="application/x-apple-diskimage""#
                    + #" sparkle:edSignature="\#(Self.escape(item.signature))" />"#
            )
            lines.append("    </item>")
        }
        lines.append("  </channel>")
        lines.append("</rss>")
        return lines.joined(separator: "\n") + "\n"
    }

    /// Splits any `]]>` in a CDATA payload across two sections, the standard way to
    /// carry one without ending the section.
    private static func escapeCDATA(_ value: String) -> String {
        value.replacingOccurrences(of: "]]>", with: "]]]]><![CDATA[>")
    }

    /// Escapes the XML metacharacters that would otherwise break an element or attribute.
    private static func escape(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }
}

/// Why a feed could not be read at all.
public enum AppcastError: Error, Equatable {
    /// The bytes are not well-formed XML, or the document ended mid-element.
    case malformedXML
}
