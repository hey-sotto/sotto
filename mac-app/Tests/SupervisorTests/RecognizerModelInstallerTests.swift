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
        sha256: String? = nil
    ) -> RecognizerModelInstaller {
        RecognizerModelInstaller(
            supportDirectory: support,
            sha256: sha256 ?? hex(payload),
            downloader: downloader,
            extractor: extractor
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

    func testRemoveDeletesTheInstalledModel() async throws {
        let subject = installer(downloader: FakeDownloader(payload: payload))
        try await subject.install { _ in }
        subject.remove()
        XCTAssertFalse(subject.isInstalled)
    }
}

/// Writes `payload` from the resume offset on, or throws `failure`.
final class FakeDownloader: ModelDownloading, @unchecked Sendable {
    let payload: Data
    let failure: Error?
    private(set) var resumeOffsets: [Int64] = []

    init(payload: Data, failure: Error? = nil) {
        self.payload = payload
        self.failure = failure
    }

    func download(
        from _: URL,
        to partial: URL,
        resumeFrom offset: Int64,
        progress: @Sendable (Int64, Int64?) -> Void
    ) async throws {
        resumeOffsets.append(offset)
        if let failure {
            throw failure
        }
        let existing = (try? Data(contentsOf: partial)) ?? Data()
        let kept = existing.prefix(Int(offset))
        try (Data(kept) + payload.dropFirst(Int(offset))).write(to: partial)
        progress(Int64(payload.count) / 2, Int64(payload.count))
        progress(Int64(payload.count), Int64(payload.count))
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
