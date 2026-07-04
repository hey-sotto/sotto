// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import TransportClient
import XCTest

final class TransportClientTests: XCTestCase {
    func testProtocolConstantsMatchTheTransportSpec() {
        XCTAssertEqual(SidecarConstants.protocolVersion, 1)
        XCTAssertEqual(SidecarConstants.dataALPN, "sotto/data/1")
        XCTAssertEqual(SidecarConstants.pairingALPN, "sotto/pair/1")
    }

    func testDefaultSocketPathIsUnderApplicationSupport() {
        let path = SidecarConstants.defaultSocketPath
        XCTAssertTrue(
            path.hasSuffix("Library/Application Support/SOTTO/sidecar.sock"),
            "unexpected default socket path: \(path)"
        )
    }

    func testClientDefaultsToTheStandardSocketPath() {
        let client = SidecarClient()
        XCTAssertEqual(client.socketPath, SidecarConstants.defaultSocketPath)
    }

    func testHelloIsNotWiredUpYet() {
        let client = SidecarClient(socketPath: "/tmp/does-not-exist.sock")
        XCTAssertThrowsError(try client.hello()) { error in
            XCTAssertEqual(error as? SidecarError, .notImplemented)
        }
    }
}
