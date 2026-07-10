// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import TransportClient
import XCTest

/// Exercises the real socket byte plumbing over a `socketpair`, so the line buffering,
/// EOF handling, and write framing are covered without a live sidecar.
final class UnixControlChannelTests: XCTestCase {
    /// Makes a connected pair; returns a channel over one end and the raw peer fd.
    private func makePair() throws -> (channel: UnixControlChannel, peer: Int32) {
        var fds = [Int32](repeating: 0, count: 2)
        let result = socketpair(AF_UNIX, SOCK_STREAM, 0, &fds)
        try XCTSkipIf(result != 0, "socketpair unavailable")
        return (UnixControlChannel(fileDescriptor: fds[0]), fds[1])
    }

    private func writeRaw(_ string: String, to descriptor: Int32) {
        let bytes = Array(string.utf8)
        bytes.withUnsafeBytes { raw in
            _ = write(descriptor, raw.baseAddress, raw.count)
        }
    }

    func testReassemblesLinesSplitAndCoalescedAcrossReads() async throws {
        let (channel, peer) = try makePair()
        defer { close(peer) }

        // A line split across writes, then two lines delivered in one write.
        writeRaw("hel", to: peer)
        writeRaw("lo\nwor", to: peer)
        writeRaw("ld\nagain\n", to: peer)

        let first = try await channel.recvLine()
        let second = try await channel.recvLine()
        let third = try await channel.recvLine()

        XCTAssertEqual(first, "hello")
        XCTAssertEqual(second, "world")
        XCTAssertEqual(third, "again")
    }

    func testReturnsNilAtEndOfStream() async throws {
        let (channel, peer) = try makePair()
        writeRaw("only\n", to: peer)
        close(peer)

        let line = try await channel.recvLine()
        let end = try await channel.recvLine()

        XCTAssertEqual(line, "only")
        XCTAssertNil(end)
    }

    func testSendWritesTheLineTerminatedByNewline() async throws {
        let (channel, peer) = try makePair()
        defer { close(peer) }

        try await channel.send(#"{"id":"1"}"#)

        var chunk = [UInt8](repeating: 0, count: 64)
        let count = read(peer, &chunk, chunk.count)
        let received = String(bytes: chunk[0 ..< max(0, count)], encoding: .utf8)
        XCTAssertEqual(received, "{\"id\":\"1\"}\n")
    }

    func testWriteProceedsWhileAReadIsParked() async throws {
        // The read parks with no data available; a concurrent send must still complete,
        // proving reads and writes do not serialize on one another (pair.cancel path).
        let (channel, peer) = try makePair()
        defer { close(peer) }

        let parkedRead = Task { try await channel.recvLine() }

        try await channel.send("ping")

        var chunk = [UInt8](repeating: 0, count: 16)
        let count = read(peer, &chunk, chunk.count)
        XCTAssertEqual(String(bytes: chunk[0 ..< max(0, count)], encoding: .utf8), "ping\n")

        // Unblock and drain the parked read so the task does not outlive the test.
        writeRaw("pong\n", to: peer)
        let line = try await parkedRead.value
        XCTAssertEqual(line, "pong")
    }

    func testMalformedUtf8LineThrows() async throws {
        let (channel, peer) = try makePair()
        defer { close(peer) }

        // 0xFF/0xFE are not valid UTF-8; the terminating newline makes readLine attempt to
        // decode the line, which must throw rather than silently yield an empty string.
        let bad: [UInt8] = [0xFF, 0xFE, 0x0A]
        bad.withUnsafeBytes { raw in
            _ = write(peer, raw.baseAddress, raw.count)
        }

        do {
            _ = try await channel.recvLine()
            XCTFail("expected a malformed-message error")
        } catch {
            XCTAssertEqual(error as? SidecarError, .malformedMessage)
        }
    }
}
