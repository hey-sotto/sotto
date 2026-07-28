// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Packaging
import XCTest

final class PackagingTests: XCTestCase {
    func testSottoManifestCarriesTheAppIdentity() {
        let manifest = BundleManifest.sotto(version: "1.2.3")
        XCTAssertEqual(manifest.bundleName, "Sotto")
        XCTAssertEqual(manifest.bundleIdentifier, "com.doyled-it.sotto.macapp")
        XCTAssertEqual(manifest.executableName, "SottoMenuBar")
        // A regular Dock app with a menu-bar companion, not a dock-less agent.
        XCTAssertFalse(manifest.isMenuBarAgent)
        // The package targets macOS 14, so the bundle must declare the same floor.
        XCTAssertEqual(manifest.minimumSystemVersion, "14.0")
    }

    func testAppBundleNameHasTheAppExtension() {
        XCTAssertEqual(BundleManifest.sotto(version: "0.1.0").appBundleName, "Sotto.app")
    }

    func testManifestIdentityComesFromTheSharedSource() {
        // The packaging script pulls the app and executable names from SottoIdentity via
        // the CLI; they must match the manifest so the copied binary, the bundle name,
        // and CFBundleExecutable cannot drift apart.
        let manifest = BundleManifest.sotto(version: "1.0.0")
        XCTAssertEqual(manifest.bundleName, SottoIdentity.bundleName)
        XCTAssertEqual(manifest.executableName, SottoIdentity.executableName)
        XCTAssertEqual(manifest.appBundleName, SottoIdentity.appBundleName)
        XCTAssertEqual(SottoIdentity.appBundleName, "Sotto.app")
    }

    func testInfoPlistParsesAsAPropertyListWithTypedValues() throws {
        let manifest = BundleManifest.sotto(version: "9.9.9")
        let data = Data(manifest.infoPlist().utf8)
        let object = try PropertyListSerialization.propertyList(from: data, format: nil)
        let dict = try XCTUnwrap(object as? [String: Any])

        XCTAssertEqual(dict["CFBundleIdentifier"] as? String, "com.doyled-it.sotto.macapp")
        XCTAssertEqual(dict["CFBundleExecutable"] as? String, "SottoMenuBar")
        XCTAssertEqual(dict["CFBundlePackageType"] as? String, "APPL")
        XCTAssertEqual(dict["CFBundleInfoDictionaryVersion"] as? String, "6.0")
        XCTAssertEqual(dict["LSMinimumSystemVersion"] as? String, "14.0")
        // LSUIElement is a real boolean, false, since SOTTO is a regular Dock app.
        XCTAssertEqual(dict["LSUIElement"] as? Bool, false)
        // The Dock/Finder icon is named so package.sh's AppIcon.icns is picked up.
        XCTAssertEqual(dict["CFBundleIconFile"] as? String, "AppIcon")
    }

    func testIconFileOmittedWhenManifestHasNone() throws {
        // A manifest without an iconFile emits no CFBundleIconFile key, leaving the
        // generic bundle icon rather than a dangling reference.
        let manifest = BundleManifest(
            bundleName: "NoIcon",
            displayName: "No Icon",
            bundleIdentifier: "com.example.noicon",
            executableName: "Exec",
            shortVersion: "1.0",
            bundleVersion: "1.0",
            minimumSystemVersion: "14.0",
            isMenuBarAgent: false
        )
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertNil(dict["CFBundleIconFile"])
    }

    func testManifestPointsAtTheBundledIconResource() throws {
        let manifest = BundleManifest.sotto(version: "1.0.0")
        XCTAssertEqual(manifest.iconFile, SottoIdentity.iconFile)
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        // CFBundleIconFile names the committed brand resource without its extension;
        // package.sh copies Resources/AppIcon.icns, so the two must agree.
        XCTAssertEqual(dict["CFBundleIconFile"] as? String, "AppIcon")
        XCTAssertEqual(SottoIdentity.iconFile, "AppIcon")
    }

    func testAnIconlessManifestOmitsTheIconKey() throws {
        let manifest = BundleManifest(
            bundleName: "Bare",
            displayName: "Bare",
            bundleIdentifier: "com.example.bare",
            executableName: "Bare",
            shortVersion: "1.0",
            bundleVersion: "1.0",
            minimumSystemVersion: "14.0",
            isMenuBarAgent: false
        )
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        // An empty CFBundleIconFile makes Finder show a broken generic icon, so the key
        // is omitted entirely when there is no icon rather than emitted blank.
        XCTAssertNil(dict["CFBundleIconFile"])
    }

    func testVersionFlowsIntoBothVersionKeys() throws {
        let manifest = BundleManifest.sotto(version: "3.14.15")
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertEqual(dict["CFBundleShortVersionString"] as? String, "3.14.15")
        XCTAssertEqual(dict["CFBundleVersion"] as? String, "3.14.15")
    }

    func testInfoPlistEscapesXMLSpecialCharacters() throws {
        let manifest = BundleManifest(
            bundleName: "A & B",
            displayName: "A & B",
            bundleIdentifier: "com.example.<test>",
            executableName: "Exec",
            shortVersion: "1.0",
            bundleVersion: "1.0",
            minimumSystemVersion: "14.0",
            isMenuBarAgent: false
        )
        // Raw angle brackets and ampersands would break the XML; escaping keeps it
        // well-formed and round-trips back to the original strings.
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertEqual(dict["CFBundleName"] as? String, "A & B")
        XCTAssertEqual(dict["CFBundleIdentifier"] as? String, "com.example.<test>")
        XCTAssertEqual(dict["LSUIElement"] as? Bool, false)
    }

    func testTheUpdateFeedAndKeyReachTheBundleWhenTheyAreGiven() throws {
        let manifest = BundleManifest.sotto(
            version: "1.0.0",
            updateFeedURL: "https://updates.example.invalid/appcast.xml",
            updatePublicKey: "dGhpcyBpcyBub3QgYSByZWFsIGtleSBhdCBhbGwsIDMy"
        )
        let data = Data(manifest.infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertEqual(
            dict["SOTTOUpdateFeedURL"] as? String,
            "https://updates.example.invalid/appcast.xml"
        )
        XCTAssertEqual(
            dict["SOTTOUpdatePublicEDKey"] as? String,
            "dGhpcyBpcyBub3QgYSByZWFsIGtleSBhdCBhbGwsIDMy"
        )
    }

    func testABuildWithNoFeedCarriesNoUpdateKeysAtAll() throws {
        // A locally packaged bundle must not inherit anybody's feed: the keys are absent,
        // which is what makes UpdaterConfiguration return nil and the app say so.
        let data = Data(BundleManifest.sotto(version: "1.0.0").infoPlist().utf8)
        let dict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        )
        XCTAssertNil(dict["SOTTOUpdateFeedURL"])
        XCTAssertNil(dict["SOTTOUpdatePublicEDKey"])
        // An empty value is the same as no value; it must not reach the plist either.
        let blank = BundleManifest.sotto(version: "1.0.0", updateFeedURL: "  ", updatePublicKey: "")
        let blankDict = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: Data(blank.infoPlist().utf8), format: nil)
                as? [String: Any]
        )
        XCTAssertNil(blankDict["SOTTOUpdateFeedURL"])
        XCTAssertNil(blankDict["SOTTOUpdatePublicEDKey"])
    }

    func testNoBuildArtifactIsTrackedInGit() throws {
        // The packaged .app and .dmg land in mac-app/dist, which is ignored; a stale
        // bundle committed by hand once shipped a wrong Info.plist to anyone reading the
        // repo, so this keeps one from coming back.
        let repoRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // PackagingTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // mac-app
            .deletingLastPathComponent() // repo root
        guard FileManager.default.fileExists(atPath: repoRoot.appendingPathComponent(".git").path) else {
            throw XCTSkip("not a git checkout")
        }

        let git = Process()
        let pipe = Pipe()
        git.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        git.arguments = ["-C", repoRoot.path, "ls-files"]
        git.standardOutput = pipe
        git.standardError = FileHandle.nullDevice
        try git.run()
        let output = pipe.fileHandleForReading.readDataToEndOfFile()
        git.waitUntilExit()
        try XCTSkipUnless(git.terminationStatus == 0, "git ls-files did not run")

        let tracked = (String(bytes: output, encoding: .utf8) ?? "").split(separator: "\n").map(String.init)
        XCTAssertFalse(tracked.isEmpty)
        let artifacts = tracked.filter { path in
            path.contains("/dist/") || path.hasPrefix("dist/")
                || path.hasSuffix(".dmg") || path.contains(".app/")
        }
        XCTAssertEqual(artifacts, [], "build artifacts are tracked: \(artifacts)")
    }
}
