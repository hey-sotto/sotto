// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Reads a Sparkle-shaped appcast into `AppcastItem` values.
///
/// The feed is hostile input, so the parser is deliberately strict per item and lenient
/// per feed: anything an item needs to be *installable* (a parsable version, an HTTPS
/// enclosure with a positive length, and a signature) is required, and an item missing
/// any of it is dropped rather than surfaced in a degraded form. Only XML that is not
/// well-formed throws, because then there is nothing to drop.
public enum AppcastParser {
    /// Parses the feed's usable releases, in feed order.
    ///
    /// Arguments:
    ///     data: The feed bytes.
    ///
    /// Returns: The releases the app could install, in the order the feed lists them.
    ///
    /// Throws: `AppcastError.malformedXML` when the bytes are not well-formed XML.
    public static func parse(_ data: Data) throws -> [AppcastItem] {
        let delegate = FeedDelegate()
        let parser = XMLParser(data: data)
        parser.delegate = delegate
        parser.shouldProcessNamespaces = false
        guard parser.parse() else {
            throw AppcastError.malformedXML
        }
        return delegate.items
    }
}

/// The accumulating state for one `<item>` while the document streams past.
private struct PartialItem {
    var title: String?
    var shortVersion: String?
    var version: String?
    var minimumSystemVersion: String?
    var summary: String?
    var releaseNotes: String?
    var enclosureURL: String?
    var length: String?
    var signature: String?

    /// The finished item, or nil when the feed left out something it cannot be installed
    /// without.
    func finish() -> AppcastItem? {
        guard let versionText = shortVersion ?? version,
              let version = AppVersion(versionText),
              let urlText = enclosureURL,
              let url = URL(string: urlText.trimmingCharacters(in: .whitespacesAndNewlines)),
              url.scheme?.lowercased() == "https",
              url.host?.isEmpty == false,
              let length = length.flatMap({ Int64($0.trimmingCharacters(in: .whitespacesAndNewlines)) }),
              length > 0,
              // The feed controls this number and the downloader sizes a buffer with it,
              // so a release larger than any real app bundle is a dropped item, not a
              // multi-terabyte allocation.
              length <= AppcastItem.maximumLength,
              let signature = signature?.trimmingCharacters(in: .whitespacesAndNewlines),
              !signature.isEmpty
        else {
            return nil
        }
        return AppcastItem(
            version: version,
            title: title?.isEmpty == false ? title! : version.description,
            enclosureURL: url,
            length: length,
            signature: signature,
            minimumSystemVersion: minimumSystemVersion.flatMap(AppVersion.init),
            // The pane makes this a clickable link, so it gets the same scheme guard as
            // the enclosure: a file:// or custom-scheme value would let the feed pick
            // what the user's Mac opens.
            releaseNotesURL: releaseNotes
                .flatMap { URL(string: $0.trimmingCharacters(in: .whitespacesAndNewlines)) }
                .flatMap { $0.scheme?.lowercased() == "https" && $0.host?.isEmpty == false ? $0 : nil },
            summary: summary?.isEmpty == false ? summary : nil
        )
    }
}

/// Collects `<item>` elements out of the RSS stream.
private final class FeedDelegate: NSObject, XMLParserDelegate {
    /// The releases parsed so far.
    private(set) var items: [AppcastItem] = []
    /// The item being read, or nil when the parser is between items.
    private var current: PartialItem?
    /// The text of the element being read, or nil when text is not being collected.
    private var text: String?

    func parser(
        _: XMLParser,
        didStartElement elementName: String,
        namespaceURI _: String?,
        qualifiedName _: String?,
        attributes: [String: String]
    ) {
        switch elementName {
        case "item":
            current = PartialItem()
        case "enclosure":
            current?.enclosureURL = attributes["url"]
            current?.length = attributes["length"]
            current?.signature = attributes["sparkle:edSignature"] ?? attributes["edSignature"]
        default:
            break
        }
        text = ""
    }

    func parser(_: XMLParser, foundCharacters string: String) {
        text? += string
    }

    func parser(_: XMLParser, foundCDATA CDATABlock: Data) {
        guard let decoded = String(data: CDATABlock, encoding: .utf8) else {
            return
        }
        text? += decoded
    }

    func parser(
        _: XMLParser,
        didEndElement elementName: String,
        namespaceURI _: String?,
        qualifiedName _: String?
    ) {
        let value = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        text = nil
        guard current != nil else {
            return
        }
        switch elementName {
        case "item":
            if let finished = current?.finish() {
                items.append(finished)
            }
            current = nil
        case "title":
            current?.title = value
        case "sparkle:shortVersionString", "shortVersionString":
            current?.shortVersion = value
        case "sparkle:version":
            current?.version = value
        case "sparkle:minimumSystemVersion", "minimumSystemVersion":
            current?.minimumSystemVersion = value
        case "description":
            current?.summary = value
        case "sparkle:releaseNotesLink", "releaseNotesLink":
            current?.releaseNotes = value
        default:
            break
        }
    }
}
