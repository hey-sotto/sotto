// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
@testable import Supervisor
import XCTest

/// Downloads the model archive, checks its hash before extracting, and installs it.
final class RecognizerModelInstallerTests: XCTestCase {
    private var support: URL!
    private let files = FileManager.default

    override func setUpWithError() throws {
        support = files.temporaryDirectory.appendingPathComponent("rec-install-\(UUID().uuidString)")
        try files.createDirectory(at: support, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? files.removeItem(at: support)
    }

    private let payload = Data((0 ..< 4096).map { UInt8($0 % 251) })

    private func hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private func installer(
        downloader: FakeDownloader,
        extractor: FakeExtractor = FakeExtractor(),
        sha256: String? = nil,
        freeSpace: FakeFreeSpace = FakeFreeSpace(bytes: .max)
    ) -> RecognizerModelInstaller {
        RecognizerModelInstaller(
            supportDirectory: support,
            sha256: sha256 ?? hex(payload),
            archiveBytes: Int64(payload.count),
            downloader: downloader,
            extractor: extractor,
            freeSpace: freeSpace
        )
    }

    func testPinnedArchiveIsTheUpstreamReleaseAssetWithItsPinnedHash() {
        XCTAssertEqual(
            RecognizerModel.sha256,
            "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"
        )
        XCTAssertEqual(
            RecognizerModel.downloadURL.absoluteString,
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
                + "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
        )
        XCTAssertEqual(
            RecognizerModel.requiredFiles.sorted(),
            ["decoder.int8.onnx", "encoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]
        )
    }

    func testGoodHashExtractsAndInstalls() async throws {
        let downloader = FakeDownloader(payload: payload)
        let extractor = FakeExtractor()
        let subject = installer(downloader: downloader, extractor: extractor)
        XCTAssertFalse(subject.isInstalled)

        try await subject.install { _ in }

        XCTAssertTrue(subject.isInstalled)
        XCTAssertEqual(extractor.calls, 1)
        for name in RecognizerModel.requiredFiles {
            XCTAssertTrue(files.fileExists(atPath: subject.installDirectory.appendingPathComponent(name).path))
        }
        // The archive and staging are gone: nothing but the model stays on disk.
        let left = try files.contentsOfDirectory(atPath: support.path)
        XCTAssertEqual(left, [RecognizerModel.directoryName])
    }

    func testBadHashIsRefusedAndRemovedWithoutExtracting() async throws {
        let downloader = FakeDownloader(payload: payload)
        let extractor = FakeExtractor()
        let subject = installer(downloader: downloader, extractor: extractor, sha256: String(repeating: "0", count: 64))

        do {
            try await subject.install { _ in }
            XCTFail("expected a checksum failure")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .checksumMismatch)
        }
        XCTAssertEqual(extractor.calls, 0)
        XCTAssertFalse(subject.isInstalled)
        XCTAssertEqual(try files.contentsOfDirectory(atPath: support.path), [])
    }

    func testPartialDownloadResumesFromItsLength() async throws {
        let half = payload.count / 2
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try payload.prefix(half).write(to: part)
        let downloader = FakeDownloader(payload: payload)
        let subject = installer(downloader: downloader)

        try await subject.install { _ in }

        XCTAssertEqual(downloader.resumeOffsets, [Int64(half)])
        XCTAssertTrue(subject.isInstalled)
    }

    func testCorruptResumeIsRemovedAndTheNextAttemptStartsClean() async throws {
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try Data(repeating: 7, count: 100).write(to: part)
        let downloader = FakeDownloader(payload: payload)
        let subject = installer(downloader: downloader)

        do {
            try await subject.install { _ in }
            XCTFail("expected a checksum failure")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .checksumMismatch)
        }
        XCTAssertFalse(files.fileExists(atPath: part.path))

        try await subject.install { _ in }
        XCTAssertEqual(downloader.resumeOffsets, [100, 0])
        XCTAssertTrue(subject.isInstalled)
    }

    func testOfflineReportsOfflineAndInstallsNothing() async {
        let downloader = FakeDownloader(payload: payload, failure: URLError(.notConnectedToInternet))
        let subject = installer(downloader: downloader)
        do {
            try await subject.install { _ in }
            XCTFail("expected offline")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .offline)
        } catch {
            XCTFail("unexpected \(error)")
        }
        XCTAssertFalse(subject.isInstalled)
    }

    func testAnArchiveMissingAFileIsRefusedAndNothingIsInstalled() async throws {
        let extractor = FakeExtractor(skip: "joiner.int8.onnx")
        let subject = installer(downloader: FakeDownloader(payload: payload), extractor: extractor)
        do {
            try await subject.install { _ in }
            XCTFail("expected an incomplete model")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .incomplete)
        }
        XCTAssertFalse(subject.isInstalled)
        XCTAssertEqual(try files.contentsOfDirectory(atPath: support.path), [])
    }

    func testAnInstalledModelIsNotDownloadedAgain() async throws {
        let downloader = FakeDownloader(payload: payload)
        let subject = installer(downloader: downloader)
        try await subject.install { _ in }
        try await subject.install { _ in }
        XCTAssertEqual(downloader.resumeOffsets.count, 1)
    }

    func testProgressMovesThroughDownloadVerifyAndExtract() async throws {
        let subject = installer(downloader: FakeDownloader(payload: payload))
        var seen: [RecognizerInstallProgress] = []
        try await subject.install { seen.append($0) }
        XCTAssertEqual(seen.last, .extracting)
        XCTAssertTrue(seen.contains(.verifying))
        let fractions = seen.compactMap { progress -> Double? in
            if case let .downloading(fraction) = progress {
                return fraction
            }
            return nil
        }
        XCTAssertEqual(fractions.last, 1.0)
        XCTAssertEqual(fractions, fractions.sorted())
    }

    func testAPartFileAtOrBeyondTheArchiveRestartsFromZeroInsteadOfWedging() async throws {
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try Data(repeating: 7, count: payload.count + 100).write(to: part)
        // The server answers 416 to the ranged request, as GitHub does.
        let downloader = FakeDownloader(payload: payload, rangeFailure: URLError(.badServerResponse))
        let subject = installer(downloader: downloader)

        try await subject.install { _ in }

        XCTAssertEqual(downloader.resumeOffsets, [Int64(payload.count + 100), 0])
        XCTAssertTrue(subject.isInstalled)
        XCTAssertFalse(files.fileExists(atPath: part.path))
    }

    func testAPartFileBeyondAnyRealArchiveIsDeletedBeforeDownloading() async throws {
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try Data(repeating: 7, count: payload.count * 2).write(to: part)
        let downloader = FakeDownloader(payload: payload, rangeFailure: URLError(.badServerResponse))
        let subject = installer(downloader: downloader)

        try await subject.install { _ in }

        XCTAssertEqual(downloader.resumeOffsets, [0])
        XCTAssertTrue(subject.isInstalled)
    }

    func testAFailedResumeRestartsOnceAndAFailedRestartIsReported() async throws {
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try payload.prefix(100).write(to: part)
        let downloader = FakeDownloader(payload: payload, failure: URLError(.badServerResponse))
        let subject = installer(downloader: downloader)
        do {
            try await subject.install { _ in }
            XCTFail("expected a download failure")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .downloadFailed)
        }
        // One resume, one restart from zero, then it gives up.
        XCTAssertEqual(downloader.resumeOffsets, [100, 0])
    }

    func testRemoveAlsoDeletesTheStalePartFile() throws {
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        try Data(repeating: 1, count: 10).write(to: part)
        installer(downloader: FakeDownloader(payload: payload)).remove()
        XCTAssertFalse(files.fileExists(atPath: part.path))
    }

    func testRemoveDeletesTheInstalledModel() async throws {
        let subject = installer(downloader: FakeDownloader(payload: payload))
        try await subject.install { _ in }
        subject.remove()
        XCTAssertFalse(subject.isInstalled)
    }
}

/// Space, size cap and cancellation.
extension RecognizerModelInstallerTests {
    func testTooLittleFreeSpaceFailsEarlyWithoutDownloading() async {
        let downloader = FakeDownloader(payload: payload)
        let subject = installer(downloader: downloader, freeSpace: FakeFreeSpace(bytes: Int64(payload.count)))
        do {
            try await subject.install { _ in }
            XCTFail("expected a space failure")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .insufficientSpace)
        } catch {
            XCTFail("unexpected \(error)")
        }
        XCTAssertEqual(downloader.resumeOffsets, [])
    }

    func testEnoughFreeSpaceIsTwiceTheArchivePlusTheMargin() async throws {
        let need = Int64(payload.count) * 2 + RecognizerModel.freeSpaceMargin
        let short = installer(downloader: FakeDownloader(payload: payload), freeSpace: FakeFreeSpace(bytes: need - 1))
        do {
            try await short.install { _ in }
            XCTFail("one byte short must fail")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .insufficientSpace)
        }
        let exact = installer(downloader: FakeDownloader(payload: payload), freeSpace: FakeFreeSpace(bytes: need))
        try await exact.install { _ in }
        XCTAssertTrue(exact.isInstalled)
    }

    func testADownloadPastTheSizeCapIsAbortedAndDeleted() async throws {
        // The pinned archive is payload.count bytes; the endpoint sends far more.
        let flood = Data(repeating: 9, count: payload.count * 3)
        let downloader = FakeDownloader(payload: flood)
        let extractor = FakeExtractor()
        let subject = installer(downloader: downloader, extractor: extractor)
        do {
            try await subject.install { _ in }
            XCTFail("expected an oversize failure")
        } catch let error as RecognizerInstallError {
            XCTAssertEqual(error, .oversizedDownload)
        }
        XCTAssertEqual(extractor.calls, 0)
        XCTAssertEqual(try files.contentsOfDirectory(atPath: support.path), [])
    }

    func testCancelMidDownloadStopsAndKeepsThePartForResume() async throws {
        let downloader = FakeDownloader(payload: payload, cancelAfterFirstProgress: true)
        let extractor = FakeExtractor()
        let subject = installer(downloader: downloader, extractor: extractor)
        let task = Task { try await subject.install { _ in } }
        do {
            try await task.value
            XCTFail("expected cancellation")
        } catch is CancellationError {}
        XCTAssertEqual(extractor.calls, 0)
        XCTAssertFalse(subject.isInstalled)
        let part = support.appendingPathComponent("\(RecognizerModel.archiveName).part")
        XCTAssertTrue(files.fileExists(atPath: part.path), "the partial stays so the next enable resumes")
    }

    func testCancelDuringVerifyNeverExtracts() async throws {
        let extractor = FakeExtractor()
        let subject = installer(downloader: FakeDownloader(payload: payload), extractor: extractor)
        let task = Task {
            try await subject.install { step in
                if step == .verifying {
                    withUnsafeCurrentTask { $0?.cancel() }
                }
            }
        }
        do {
            try await task.value
            XCTFail("expected cancellation")
        } catch is CancellationError {}
        XCTAssertEqual(extractor.calls, 0)
        XCTAssertFalse(subject.isInstalled)
    }
}

/// Writes `payload` from the resume offset on, or throws `failure`.
final class FakeDownloader: ModelDownloading, @unchecked Sendable {
    let payload: Data
    let failure: Error?
    /// Thrown instead of downloading when the request is a ranged one (offset above zero),
    /// the way a server answers 416.
    let rangeFailure: Error?
    /// Cancels the running task after the first progress call, as the owner's Cancel does.
    let cancelAfterFirstProgress: Bool
    private(set) var resumeOffsets: [Int64] = []

    init(payload: Data, failure: Error? = nil, rangeFailure: Error? = nil, cancelAfterFirstProgress: Bool = false) {
        self.payload = payload
        self.failure = failure
        self.rangeFailure = rangeFailure
        self.cancelAfterFirstProgress = cancelAfterFirstProgress
    }

    func download(
        from _: URL,
        to partial: URL,
        resumeFrom offset: Int64,
        progress: @Sendable (Int64, Int64?) throws -> Void
    ) async throws {
        resumeOffsets.append(offset)
        if let failure {
            throw failure
        }
        if offset > 0, let rangeFailure {
            throw rangeFailure
        }
        let existing = (try? Data(contentsOf: partial)) ?? Data()
        let kept = existing.prefix(Int(offset))
        try (Data(kept) + payload.dropFirst(Int(offset))).write(to: partial)
        try progress(Int64(payload.count) / 2, Int64(payload.count))
        if cancelAfterFirstProgress {
            withUnsafeCurrentTask { $0?.cancel() }
        }
        try progress(Int64(payload.count), Int64(payload.count))
    }
}

/// A free-space reading that does not depend on the machine running the tests.
struct FakeFreeSpace: FreeSpaceProviding {
    let bytes: Int64

    func availableBytes(at _: URL) -> Int64? {
        bytes
    }
}

/// Lays down the model files the real archive carries, in its top-level folder.
final class FakeExtractor: ArchiveExtracting, @unchecked Sendable {
    private(set) var calls = 0
    private let skip: String?

    init(skip: String? = nil) {
        self.skip = skip
    }

    func extract(archive _: URL, into directory: URL) throws {
        calls += 1
        let top = directory.appendingPathComponent(RecognizerModel.directoryName)
        try FileManager.default.createDirectory(at: top, withIntermediateDirectories: true)
        for name in RecognizerModel.requiredFiles where name != skip {
            try Data("x".utf8).write(to: top.appendingPathComponent(name))
        }
    }
}
