// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import OrchestratorClient
import XCTest

/// The SSE line decoder (`docs/specs/api.md` section 8.2): one event per blank-line
/// terminated block, `data:` fields concatenated with newlines, comments and unknown
/// fields ignored, and the literal `[DONE]` sentinel surfaced as itself.
final class ServerSentEventsTests: XCTestCase {
    private func decode(_ lines: [String]) -> [String] {
        var decoder = SSEDecoder()
        var payloads: [String] = []
        for line in lines {
            payloads.append(contentsOf: decoder.consume(line))
        }
        payloads.append(contentsOf: decoder.finish())
        return payloads
    }

    func testOneEventPerBlankLineTerminatedBlock() {
        XCTAssertEqual(decode(["data: one", "", "data: two", ""]), ["one", "two"])
    }

    func testDataFieldsInOneBlockJoinWithNewlines() {
        XCTAssertEqual(decode(["data: first", "data: second", ""]), ["first\nsecond"])
    }

    func testOnlyASingleLeadingSpaceIsStripped() {
        XCTAssertEqual(decode(["data:  padded", ""]), [" padded"])
    }

    func testCommentsAndUnknownFieldsAreIgnored() {
        XCTAssertEqual(decode([": keep-alive", "event: message", "id: 7", "data: body", ""]), ["body"])
    }

    func testTheDoneSentinelIsSurfacedVerbatim() {
        XCTAssertEqual(decode(["data: [DONE]", ""]), [OrchestratorConstants.doneSentinel])
    }

    func testCarriageReturnsAreToleratedInLineEndings() {
        XCTAssertEqual(decode(["data: one\r", "\r"]), ["one"])
    }

    func testAnUnterminatedTrailingBlockIsStillFlushed() {
        XCTAssertEqual(decode(["data: last"]), ["last"])
    }

    func testABlankLineWithNoDataEmitsNothing() {
        XCTAssertEqual(decode(["", "", "data: one", ""]), ["one"])
    }
}
