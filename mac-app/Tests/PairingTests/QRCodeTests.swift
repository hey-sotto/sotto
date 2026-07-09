// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Pairing
import XCTest

final class QRCodeTests: XCTestCase {
    func testGeneratesABitmapForATicket() throws {
        let image = try XCTUnwrap(QRCode.cgImage(for: "nodeac4h2z2"))
        XCTAssertGreaterThan(image.width, 0)
        XCTAssertGreaterThan(image.height, 0)
    }

    func testScaleEnlargesTheBitmap() throws {
        let small = try XCTUnwrap(QRCode.cgImage(for: "nodeac4h2z2", scale: 4))
        let large = try XCTUnwrap(QRCode.cgImage(for: "nodeac4h2z2", scale: 12))
        XCTAssertGreaterThan(large.width, small.width)
    }

    func testEmptyStringYieldsNoBitmap() {
        XCTAssertNil(QRCode.cgImage(for: ""))
    }
}
