// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// The extraction guard: a hostile entry list is refused before anything is unpacked. The hash
/// stays the trust anchor; this is defense in depth.
final class ArchiveEntryGuardTests: XCTestCase {
    func testHostileEntriesAreRefused() {
        let hostile: [ArchiveEntry] = [
            ArchiveEntry(path: "/etc/passwd"),
            ArchiveEntry(path: "model/../../escape.txt"),
            ArchiveEntry(path: "model/link", link: .symbolic("/etc")),
            ArchiveEntry(path: "model/link", link: .symbolic("../../outside")),
            ArchiveEntry(path: "model/deep/link", link: .symbolic("../../../outside")),
            ArchiveEntry(path: "model/hard", link: .hard("/etc/passwd")),
            ArchiveEntry(path: "model/hard", link: .hard("../outside")),
            ArchiveEntry(path: "d/l", link: .symbolic("..")),
            ArchiveEntry(path: "model/inside", link: .symbolic("a/../b")),
        ]
        for entry in hostile {
            XCTAssertThrowsError(try ArchiveEntryGuard.validate([entry]), "\(entry)") { error in
                XCTAssertEqual(error as? RecognizerInstallError, .extractFailed)
            }
        }
    }

    func testOrdinaryEntriesPass() throws {
        try ArchiveEntryGuard.validate([
            ArchiveEntry(path: "model/"),
            ArchiveEntry(path: "model/encoder.int8.onnx"),
            ArchiveEntry(path: "model/test_wavs/a.wav"),
            ArchiveEntry(path: "model/deep/link", link: .symbolic("sibling.txt")),
            ArchiveEntry(path: "model/hard", link: .hard("model/encoder.int8.onnx")),
        ])
    }

    func testAChainOfLinksThatEndsOutsideStagingIsRefused() {
        // `d/l` resolves to the staging root and `l2` to its parent, so `l2/x` would escape.
        let chain: [ArchiveEntry] = [
            ArchiveEntry(path: "d/"),
            ArchiveEntry(path: "d/l", link: .symbolic("..")),
            ArchiveEntry(path: "l2", link: .symbolic("d/l/..")),
            ArchiveEntry(path: "l2/x"),
        ]
        XCTAssertThrowsError(try ArchiveEntryGuard.validate(chain)) { error in
            XCTAssertEqual(error as? RecognizerInstallError, .extractFailed)
        }
    }

    func testAnEntryWrittenThroughASymlinkIsRefused() {
        let throughLink: [ArchiveEntry] = [
            ArchiveEntry(path: "model/"),
            ArchiveEntry(path: "model/dir", link: .symbolic("elsewhere")),
            ArchiveEntry(path: "model/dir/x.txt"),
        ]
        XCTAssertThrowsError(try ArchiveEntryGuard.validate(throughLink)) { error in
            XCTAssertEqual(error as? RecognizerInstallError, .extractFailed)
        }
        // The link comes after the entry it shadows: still refused.
        XCTAssertThrowsError(try ArchiveEntryGuard.validate(Array(throughLink.reversed())))
    }

    func testVerboseListingParsesNamesAndLinkTargets() throws {
        let listing = """
        drwxr-xr-x  0 root   wheel       0 Dec 21 10:00 model/
        -rw-r--r--  0 root   wheel   12345 Dec 21 10:00 model/tokens.txt
        lrwxr-xr-x  0 root   wheel       0 Dec 21 10:00 model/link -> /etc
        hrw-r--r--  0 root   wheel       0 Dec 21 10:00 model/hard link to ../outside
        """
        let entries = try ArchiveEntryGuard.parse(verboseListing: listing)
        XCTAssertEqual(entries.map(\.path), ["model/", "model/tokens.txt", "model/link", "model/hard"])
        XCTAssertEqual(entries[2].link, .symbolic("/etc"))
        XCTAssertEqual(entries[3].link, .hard("../outside"))
        XCTAssertThrowsError(try ArchiveEntryGuard.parse(verboseListing: "garbage line"))
    }

    func testTarExtractorRefusesARealArchiveWithAnEscapingSymlink() async throws {
        let work = FileManager.default.temporaryDirectory.appendingPathComponent("guard-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: work) }
        let source = work.appendingPathComponent("src/model")
        try FileManager.default.createDirectory(at: source, withIntermediateDirectories: true)
        try Data("x".utf8).write(to: source.appendingPathComponent("tokens.txt"))
        try FileManager.default.createSymbolicLink(
            at: source.appendingPathComponent("link"), withDestinationURL: URL(fileURLWithPath: "/etc")
        )
        let archive = work.appendingPathComponent("a.tar.bz2")
        let tar = Process()
        tar.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        tar.arguments = ["-cjf", archive.path, "-C", work.appendingPathComponent("src").path, "model"]
        try tar.run()
        tar.waitUntilExit()
        let target = work.appendingPathComponent("out")
        try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)

        await XCTAssertThrowsErrorAsync(try await TarArchiveExtractor().extract(archive: archive, into: target))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: target.path), [])
    }

    func testTarExtractorUnpacksAnOrdinaryArchive() async throws {
        let work = FileManager.default.temporaryDirectory.appendingPathComponent("guard-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: work) }
        let source = work.appendingPathComponent("src/model")
        try FileManager.default.createDirectory(at: source, withIntermediateDirectories: true)
        try Data("x".utf8).write(to: source.appendingPathComponent("tokens.txt"))
        let archive = work.appendingPathComponent("a.tar.bz2")
        let tar = Process()
        tar.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        tar.arguments = ["-cjf", archive.path, "-C", work.appendingPathComponent("src").path, "model"]
        try tar.run()
        tar.waitUntilExit()
        let target = work.appendingPathComponent("out")
        try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)

        try await TarArchiveExtractor().extract(archive: archive, into: target)
        XCTAssertTrue(FileManager.default.fileExists(atPath: target.appendingPathComponent("model/tokens.txt").path))
    }

    func testCancellingTheTaskTerminatesTheRunningTar() async throws {
        let work = FileManager.default.temporaryDirectory.appendingPathComponent("guard-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: work) }
        try FileManager.default.createDirectory(at: work, withIntermediateDirectories: true)
        // A stand-in for tar that ignores its arguments and runs for a minute.
        let slow = work.appendingPathComponent("slow-tar")
        try Data("#!/bin/sh\nsleep 60\n".utf8).write(to: slow)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: slow.path)
        let extractor = TarArchiveExtractor(executable: slow)
        let started = Date()
        let task = Task { try await extractor.extract(archive: work.appendingPathComponent("a"), into: work) }
        try await Task.sleep(nanoseconds: 300_000_000)
        task.cancel()
        do {
            try await task.value
            XCTFail("expected cancellation")
        } catch is CancellationError {}
        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "cancel must not wait for tar to finish")
    }

    func testADotPrefixedSymlinkStillGuardsEntriesBeneathIt() {
        let entries: [ArchiveEntry] = [
            ArchiveEntry(path: "./l", link: .symbolic("sub")),
            ArchiveEntry(path: "l/x"),
        ]
        XCTAssertThrowsError(try ArchiveEntryGuard.validate(entries)) { error in
            XCTAssertEqual(error as? RecognizerInstallError, .extractFailed)
        }
    }

    func testASymlinkIsMatchedWithoutRegardToCase() {
        let entries: [ArchiveEntry] = [
            ArchiveEntry(path: "L", link: .symbolic("sub")),
            ArchiveEntry(path: "l/x"),
        ]
        XCTAssertThrowsError(try ArchiveEntryGuard.validate(entries)) { error in
            XCTAssertEqual(error as? RecognizerInstallError, .extractFailed)
        }
    }

    func testNestedPlainFilesStillPass() throws {
        try ArchiveEntryGuard.validate([
            ArchiveEntry(path: "./model/"),
            ArchiveEntry(path: "./model/a/b/c.txt"),
            ArchiveEntry(path: "model/A/d.txt"),
        ])
    }
}

private func XCTAssertThrowsErrorAsync(
    _ expression: @autoclosure () async throws -> some Any,
    file: StaticString = #filePath,
    line: UInt = #line
) async {
    do {
        _ = try await expression()
        XCTFail("expected an error", file: file, line: line)
    } catch {}
}
