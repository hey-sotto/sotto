// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Updater
import XCTest

/// A feed with two usable releases, the newer one second so ordering cannot come for free.
private let twoItemFeed = """
<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
  <channel>
    <title>Sotto</title>
    <item>
      <title>Version 0.14.0</title>
      <sparkle:shortVersionString>0.14.0</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>14.0</sparkle:minimumSystemVersion>
      <description>Older release.</description>
      <enclosure url="https://example.invalid/Sotto-0.14.0.dmg" length="100"
                 type="application/x-apple-diskimage" sparkle:edSignature="c2lnLTE=" />
    </item>
    <item>
      <title>Version 0.15.0</title>
      <sparkle:shortVersionString>0.15.0</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>15.0</sparkle:minimumSystemVersion>
      <description><![CDATA[Newer <b>release</b>.]]></description>
      <sparkle:releaseNotesLink>https://example.invalid/notes/0.15.0</sparkle:releaseNotesLink>
      <enclosure url="https://example.invalid/Sotto-0.15.0.dmg" length="2048"
                 type="application/x-apple-diskimage" sparkle:edSignature="c2lnLTI=" />
    </item>
  </channel>
</rss>
"""

final class AppcastParserTests: XCTestCase {
    func testParsesEveryUsableItem() throws {
        let items = try AppcastParser.parse(Data(twoItemFeed.utf8))
        XCTAssertEqual(items.count, 2)

        let older = items[0]
        XCTAssertEqual(older.version, AppVersion("0.14.0"))
        XCTAssertEqual(older.title, "Version 0.14.0")
        XCTAssertEqual(older.enclosureURL.absoluteString, "https://example.invalid/Sotto-0.14.0.dmg")
        XCTAssertEqual(older.length, 100)
        XCTAssertEqual(older.signature, "c2lnLTE=")
        XCTAssertEqual(older.minimumSystemVersion, AppVersion("14.0"))
        XCTAssertEqual(older.summary, "Older release.")
        XCTAssertNil(older.releaseNotesURL)
    }

    func testKeepsCDATAAndTheReleaseNotesLink() throws {
        let newer = try AppcastParser.parse(Data(twoItemFeed.utf8))[1]
        XCTAssertEqual(newer.summary, "Newer <b>release</b>.")
        XCTAssertEqual(newer.releaseNotesURL?.absoluteString, "https://example.invalid/notes/0.15.0")
        XCTAssertEqual(newer.minimumSystemVersion, AppVersion("15.0"))
    }

    func testFallsBackToSparkleVersionWhenThereIsNoShortVersion() throws {
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item>
          <sparkle:version>3.4.5</sparkle:version>
          <enclosure url="https://example.invalid/a.dmg" length="7" sparkle:edSignature="c2ln" />
        </item></channel></rss>
        """
        let items = try AppcastParser.parse(Data(feed.utf8))
        XCTAssertEqual(items.first?.version, AppVersion("3.4.5"))
        // With no <title>, the item still names itself from its version.
        XCTAssertEqual(items.first?.title, "3.4.5")
    }

    func testDropsAnItemWithNoSignature() throws {
        // An unsigned enclosure can never be installed, so it must not even be offered:
        // the signature is the whole trust anchor, the feed itself is untrusted.
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item>
          <sparkle:shortVersionString>9.9.9</sparkle:shortVersionString>
          <enclosure url="https://example.invalid/a.dmg" length="7" />
        </item></channel></rss>
        """
        XCTAssertEqual(try AppcastParser.parse(Data(feed.utf8)).count, 0)
    }

    func testDropsItemsThatAreMissingAnythingElseRequired() throws {
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>
          <item><enclosure url="https://e.invalid/a.dmg" length="7" sparkle:edSignature="c2ln" /></item>
          <item><sparkle:shortVersionString>1.0.0</sparkle:shortVersionString></item>
          <item>
            <sparkle:shortVersionString>not-a-version</sparkle:shortVersionString>
            <enclosure url="https://e.invalid/b.dmg" length="7" sparkle:edSignature="c2ln" />
          </item>
          <item>
            <sparkle:shortVersionString>1.0.0</sparkle:shortVersionString>
            <enclosure url="not a url" length="7" sparkle:edSignature="c2ln" />
          </item>
          <item>
            <sparkle:shortVersionString>1.0.0</sparkle:shortVersionString>
            <enclosure url="https://e.invalid/c.dmg" length="0" sparkle:edSignature="c2ln" />
          </item>
        </channel></rss>
        """
        XCTAssertEqual(try AppcastParser.parse(Data(feed.utf8)).count, 0)
    }

    func testRejectsAnEnclosureThatIsNotHTTPS() throws {
        // The bytes are signature-checked either way, but a plaintext download is a
        // free downgrade oracle for anyone on the path; refuse it outright.
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item>
          <sparkle:shortVersionString>1.0.0</sparkle:shortVersionString>
          <enclosure url="http://example.invalid/a.dmg" length="7" sparkle:edSignature="c2ln" />
        </item></channel></rss>
        """
        XCTAssertEqual(try AppcastParser.parse(Data(feed.utf8)).count, 0)
    }

    func testDropsAnItemWhoseLengthIsAbsurd() throws {
        // The length is attacker-controlled and is used to size a buffer, so a feed
        // claiming a petabyte must be dropped rather than reach the downloader.
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item>
          <sparkle:shortVersionString>1.0.0</sparkle:shortVersionString>
          <enclosure url="https://e.invalid/a.dmg" length="1125899906842624" sparkle:edSignature="c2ln" />
        </item></channel></rss>
        """
        XCTAssertEqual(try AppcastParser.parse(Data(feed.utf8)).count, 0)
        XCTAssertLessThanOrEqual(AppcastItem.maximumLength, 4 << 30)
    }

    func testIgnoresAReleaseNotesLinkThatIsNotHTTPS() throws {
        // The pane renders this as a clickable link, so a file:// or custom-scheme value
        // would be the feed choosing what the user's Mac opens.
        let feed = """
        <rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item>
          <sparkle:shortVersionString>1.0.0</sparkle:shortVersionString>
          <sparkle:releaseNotesLink>file:///Applications/Evil.app</sparkle:releaseNotesLink>
          <enclosure url="https://e.invalid/a.dmg" length="7" sparkle:edSignature="c2ln" />
        </item></channel></rss>
        """
        let items = try AppcastParser.parse(Data(feed.utf8))
        XCTAssertEqual(items.count, 1, "the release itself is still usable")
        XCTAssertNil(items.first?.releaseNotesURL)
    }

    func testThrowsOnXMLThatIsNotAFeed() {
        XCTAssertThrowsError(try AppcastParser.parse(Data("<rss><channel>".utf8))) { error in
            XCTAssertEqual(error as? AppcastError, .malformedXML)
        }
        XCTAssertThrowsError(try AppcastParser.parse(Data("not xml at all".utf8)))
    }

    func testRendersAFeedItCanReadBack() throws {
        // The release flow writes the feed with the same code that reads it, so a
        // published appcast cannot drift from what the app accepts.
        let item = try AppcastItem(
            version: XCTUnwrap(AppVersion("1.2.3")),
            title: "Version 1.2.3",
            enclosureURL: XCTUnwrap(URL(string: "https://example.invalid/Sotto-1.2.3.dmg")),
            length: 4096,
            signature: "c2lnbmF0dXJl",
            minimumSystemVersion: AppVersion("14.0"),
            releaseNotesURL: URL(string: "https://example.invalid/notes"),
            summary: "Fixes & <things>, and the ]]> bug."
        )
        let rendered = Appcast(title: "Sotto", items: [item]).rss()

        let parsed = try AppcastParser.parse(Data(rendered.utf8))
        XCTAssertEqual(parsed, [item])
    }
}

final class UpdateCheckTests: XCTestCase {
    private func item(_ version: String, minimumSystem: String? = "14.0") -> AppcastItem {
        AppcastItem(
            version: AppVersion(version)!,
            title: "Version \(version)",
            enclosureURL: URL(string: "https://example.invalid/Sotto-\(version).dmg")!,
            length: 10,
            signature: "c2ln",
            minimumSystemVersion: minimumSystem.flatMap(AppVersion.init),
            releaseNotesURL: nil,
            summary: nil
        )
    }

    func testPicksTheNewestUsableRelease() throws {
        let candidate = try UpdateCheck.candidate(
            in: [item("0.14.0"), item("1.0.0"), item("0.15.0")],
            currentVersion: XCTUnwrap(AppVersion("0.14.0")),
            systemVersion: XCTUnwrap(AppVersion("15.2")),
            skipping: nil
        )
        XCTAssertEqual(candidate?.version, AppVersion("1.0.0"))
    }

    func testIgnoresReleasesThatAreNotNewer() throws {
        XCTAssertNil(try UpdateCheck.candidate(
            in: [item("0.14.0"), item("0.13.0")],
            currentVersion: XCTUnwrap(AppVersion("0.14.0")),
            systemVersion: XCTUnwrap(AppVersion("15.2")),
            skipping: nil
        ))
    }

    func testIgnoresReleasesThisMacCannotRun() throws {
        // Offering an update that will not launch is worse than offering none.
        let candidate = try UpdateCheck.candidate(
            in: [item("2.0.0", minimumSystem: "26.0"), item("1.0.0", minimumSystem: "14.0")],
            currentVersion: XCTUnwrap(AppVersion("0.14.0")),
            systemVersion: XCTUnwrap(AppVersion("15.2")),
            skipping: nil
        )
        XCTAssertEqual(candidate?.version, AppVersion("1.0.0"))
    }

    func testAnItemWithNoSystemFloorIsAlwaysRunnable() throws {
        let candidate = try UpdateCheck.candidate(
            in: [item("1.0.0", minimumSystem: nil)],
            currentVersion: XCTUnwrap(AppVersion("0.1.0")),
            systemVersion: XCTUnwrap(AppVersion("14.0")),
            skipping: nil
        )
        XCTAssertEqual(candidate?.version, AppVersion("1.0.0"))
    }

    func testSkippingHidesOnlyThatVersion() throws {
        let items = [item("1.0.0"), item("1.1.0")]
        let skipped = try UpdateCheck.candidate(
            in: items,
            currentVersion: XCTUnwrap(AppVersion("0.14.0")),
            systemVersion: XCTUnwrap(AppVersion("15.2")),
            skipping: AppVersion("1.1.0")
        )
        XCTAssertEqual(skipped?.version, AppVersion("1.0.0"), "the older release is still offered")

        let none = try UpdateCheck.candidate(
            in: [item("1.1.0")],
            currentVersion: XCTUnwrap(AppVersion("1.0.0")),
            systemVersion: XCTUnwrap(AppVersion("15.2")),
            skipping: AppVersion("1.1.0")
        )
        XCTAssertNil(none)
    }
}
