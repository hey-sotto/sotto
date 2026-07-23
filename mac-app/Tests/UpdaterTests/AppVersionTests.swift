// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Updater
import XCTest

final class AppVersionTests: XCTestCase {
    func testParsesADottedRelease() throws {
        let version = try XCTUnwrap(AppVersion("0.14.2"))
        XCTAssertEqual(version.numbers, [0, 14, 2])
        XCTAssertNil(version.prerelease)
        XCTAssertEqual(version.description, "0.14.2")
    }

    func testAcceptsAShortVersionAndAVPrefix() {
        XCTAssertEqual(AppVersion("14")?.numbers, [14])
        XCTAssertEqual(AppVersion("v1.2.3")?.numbers, [1, 2, 3])
        XCTAssertEqual(AppVersion("  1.2 ")?.numbers, [1, 2])
    }

    func testRejectsWhatIsNotAVersion() {
        XCTAssertNil(AppVersion(""))
        XCTAssertNil(AppVersion("latest"))
        XCTAssertNil(AppVersion("1.x.3"))
        XCTAssertNil(AppVersion("1..3"))
        XCTAssertNil(AppVersion("-1.2"))
    }

    func testComparesNumerically() throws {
        XCTAssertLessThan(try XCTUnwrap(AppVersion("0.9.0")), try XCTUnwrap(AppVersion("0.10.0")))
        XCTAssertLessThan(try XCTUnwrap(AppVersion("1.2.3")), try XCTUnwrap(AppVersion("1.3.0")))
        XCTAssertGreaterThan(try XCTUnwrap(AppVersion("2.0.0")), try XCTUnwrap(AppVersion("1.99.99")))
    }

    func testPadsMissingComponentsWithZero() throws {
        // A bundle that says "14.0" and a system that says "14" are the same floor.
        XCTAssertEqual(AppVersion("14"), AppVersion("14.0.0"))
        XCTAssertLessThan(try XCTUnwrap(AppVersion("14")), try XCTUnwrap(AppVersion("14.1")))
    }

    func testAPrereleaseSortsBeforeItsRelease() throws {
        // The engine builds carry suffixes; a -dev build must not look newer than the
        // release it leads to, or the updater would never offer the real one.
        XCTAssertLessThan(try XCTUnwrap(AppVersion("1.2.0-dev")), try XCTUnwrap(AppVersion("1.2.0")))
        XCTAssertLessThan(try XCTUnwrap(AppVersion("1.2.0-rc.1")), try XCTUnwrap(AppVersion("1.2.0-rc.2")))
        XCTAssertLessThan(try XCTUnwrap(AppVersion("1.2.0-rc.9")), try XCTUnwrap(AppVersion("1.2.0-rc.10")))
        XCTAssertLessThan(try XCTUnwrap(AppVersion("1.2.0-alpha")), try XCTUnwrap(AppVersion("1.2.0-beta")))
        XCTAssertGreaterThan(try XCTUnwrap(AppVersion("1.2.1-dev")), try XCTUnwrap(AppVersion("1.2.0")))
    }

    func testKeepsThePrereleaseInTheDescription() {
        XCTAssertEqual(AppVersion("1.2.0-rc.1")?.description, "1.2.0-rc.1")
        XCTAssertEqual(AppVersion("1.2.0-rc.1")?.prerelease, "rc.1")
    }

    func testEqualityIgnoresPadding() {
        XCTAssertEqual(AppVersion("1.0"), AppVersion("1.0.0"))
        XCTAssertNotEqual(AppVersion("1.0.0"), AppVersion("1.0.0-dev"))
    }
}
