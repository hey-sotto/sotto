// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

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
    private(set) var started = false
    private let skip: String?
    /// Waits for cancellation, the way the real extractor stops its `tar` when the task is cancelled.
    private let blocksUntilCancelled: Bool

    init(skip: String? = nil, blocksUntilCancelled: Bool = false) {
        self.skip = skip
        self.blocksUntilCancelled = blocksUntilCancelled
    }

    func extract(archive _: URL, into directory: URL) async throws {
        calls += 1
        started = true
        if blocksUntilCancelled {
            try await Task.sleep(nanoseconds: 30_000_000_000)
        }
        let top = directory.appendingPathComponent(RecognizerModel.directoryName)
        try FileManager.default.createDirectory(at: top, withIntermediateDirectories: true)
        for name in RecognizerModel.requiredFiles where name != skip {
            try Data("x".utf8).write(to: top.appendingPathComponent(name))
        }
    }
}
