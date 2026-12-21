// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
import Foundation

/// Where an install is, for the Models pane.
public enum RecognizerInstallProgress: Sendable, Equatable {
    /// Bytes are arriving. The fraction is 0...1, or nil while the size is unknown.
    case downloading(Double?)
    /// The archive is whole and its hash is being checked.
    case verifying
    /// The hash matched and the archive is being unpacked.
    case extracting
}

/// Why an install did not finish.
public enum RecognizerInstallError: Error, Equatable, Sendable {
    /// There is no network route, so nothing could be fetched.
    case offline
    /// The download failed for another reason.
    case downloadFailed
    /// The archive's hash is not the pinned one. The file was deleted, nothing was unpacked.
    case checksumMismatch
    /// The archive did not unpack.
    case extractFailed
    /// The archive unpacked without every file the service needs.
    case incomplete
    /// The disk does not have room for the download and its unpacked copy.
    case insufficientSpace
    /// The endpoint sent more than the pinned archive's size allows. The partial file was deleted.
    case oversizedDownload
}

/// Reads how much room a volume has, so the install can fail early. A seam for tests.
public protocol FreeSpaceProviding: Sendable {
    /// Bytes available for important data on the volume holding `url`, or nil when unknown.
    func availableBytes(at url: URL) -> Int64?
}

/// The real reading, from `volumeAvailableCapacityForImportantUsage`.
public struct VolumeFreeSpace: FreeSpaceProviding {
    /// Creates the provider.
    public init() {}

    public func availableBytes(at url: URL) -> Int64? {
        try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            .volumeAvailableCapacityForImportantUsage
    }
}

/// Fetches a URL into a partial file. A seam so the install flow runs without a network.
public protocol ModelDownloading: Sendable {
    /// Appends the body of `url` to `partial`, continuing from `offset` bytes.
    ///
    /// - Parameters:
    ///   - url: The file to fetch.
    ///   - partial: The file being filled. Holds `offset` bytes already when resuming.
    ///   - offset: How many bytes of `partial` to keep. An implementation whose server cannot
    ///     resume starts over and truncates the file.
    ///   - progress: Called with bytes received so far and the total, when known. It throws to stop
    ///     the download (cancelled, or past the size cap); the implementation lets that propagate.
    func download(
        from url: URL,
        to partial: URL,
        resumeFrom offset: Int64,
        progress: @Sendable (Int64, Int64?) throws -> Void
    ) async throws
}

/// Unpacks a `.tar.bz2`. A seam so the flow is testable without the 482 MB archive.
public protocol ArchiveExtracting: Sendable {
    /// Unpacks `archive` into `directory`.
    ///
    /// Cancelling the calling task stops the work and throws `CancellationError`.
    func extract(archive: URL, into directory: URL) async throws
}

/// Installs the recognizer model: download, verify, then unpack.
///
/// The hash is checked on the finished archive before a single byte is extracted. A mismatch
/// deletes the archive and its partial file, so the next try starts clean and a bad file is
/// never kept. The unpack goes to a staging folder and moves into place only when every
/// required file is there, so a half-installed model is never visible to the service.
///
/// Before downloading it checks free space (twice the archive plus a margin) and it cuts a
/// download off past the pinned size plus a small tolerance, deleting the partial file. A
/// partial file at or past that size, or one the server refuses to resume (416), is deleted and
/// the download restarts from zero once.
///
/// Cancelling (the task is cancelled) stops at the next chunk or stage boundary and keeps the
/// partial file, so the next enable resumes. Nothing is extracted after a cancel.
public struct RecognizerModelInstaller: Sendable {
    private let supportDirectory: URL
    private let sha256: String
    private let downloader: ModelDownloading
    private let extractor: ArchiveExtracting
    private let archiveBytes: Int64
    private let freeSpace: FreeSpaceProviding

    /// Creates an installer.
    ///
    /// - Parameters:
    ///   - supportDirectory: Where the model folder is created. Defaults to the app's own.
    ///   - sha256: The archive hash to require. Defaults to the pinned one.
    ///   - archiveBytes: The pinned archive's size. Defaults to the known one.
    ///   - downloader: How bytes are fetched. Defaults to `URLSession` with resume.
    ///   - extractor: How the archive is unpacked. Defaults to `/usr/bin/tar`.
    ///   - freeSpace: How free space is read. Defaults to the volume's own figure.
    public init(
        supportDirectory: URL = RecognizerModel.supportDirectory,
        sha256: String = RecognizerModel.sha256,
        archiveBytes: Int64 = RecognizerModel.archiveBytes,
        downloader: ModelDownloading = URLSessionModelDownloader(),
        extractor: ArchiveExtracting = TarArchiveExtractor(),
        freeSpace: FreeSpaceProviding = VolumeFreeSpace()
    ) {
        self.archiveBytes = archiveBytes
        self.freeSpace = freeSpace
        self.supportDirectory = supportDirectory
        self.sha256 = sha256
        self.downloader = downloader
        self.extractor = extractor
    }

    /// The folder the service reads.
    public var installDirectory: URL {
        supportDirectory.appendingPathComponent(RecognizerModel.directoryName, isDirectory: true)
    }

    /// Whether every required file is in place.
    public var isInstalled: Bool {
        RecognizerModel.requiredFiles.allSatisfy {
            FileManager.default.fileExists(atPath: installDirectory.appendingPathComponent($0).path)
        }
    }

    private var partialFile: URL {
        supportDirectory.appendingPathComponent("\(RecognizerModel.archiveName).part")
    }

    /// The most a download may write: the pinned size plus the tolerance.
    private var maxBytes: Int64 {
        RecognizerModel.cap(for: archiveBytes)
    }

    /// Deletes the installed model and any partial download.
    public func remove() {
        try? FileManager.default.removeItem(at: installDirectory)
        try? FileManager.default.removeItem(at: partialFile)
    }

    /// Downloads, verifies and unpacks the model. Does nothing when it is installed.
    ///
    /// - Parameter progress: Called as the install moves along.
    /// - Throws: `RecognizerInstallError`, or `CancellationError` when the task is cancelled.
    public func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws {
        if isInstalled {
            return
        }
        let files = FileManager.default
        try files.createDirectory(at: supportDirectory, withIntermediateDirectories: true)
        let partial = partialFile
        var offset = Self.size(of: partial)
        if offset >= maxBytes {
            // Larger than any real archive: it can never resume, so start over.
            try? files.removeItem(at: partial)
            offset = 0
        }
        let needed = archiveBytes * 2 + RecognizerModel.freeSpaceMargin
        let free = freeSpace.availableBytes(at: supportDirectory) ?? needed
        guard free >= needed else { throw RecognizerInstallError.insufficientSpace }
        try Task.checkCancellation()

        do {
            try await fetch(into: partial, from: offset, progress: progress)
        } catch RecognizerInstallError.downloadFailed where offset > 0 {
            // The server refused the resume (416 or another non-2xx): drop the partial, retry once.
            try? files.removeItem(at: partial)
            try await fetch(into: partial, from: 0, progress: progress)
        }

        try Task.checkCancellation()
        progress(.verifying)
        guard let digest = try Self.hash(of: partial), digest == sha256.lowercased() else {
            try? files.removeItem(at: partial)
            throw RecognizerInstallError.checksumMismatch
        }

        try Task.checkCancellation()
        progress(.extracting)
        let staging = supportDirectory.appendingPathComponent(".staging-\(UUID().uuidString)", isDirectory: true)
        defer { try? files.removeItem(at: staging) }
        do {
            try files.createDirectory(at: staging, withIntermediateDirectories: true)
            try await extractor.extract(archive: partial, into: staging)
        } catch is CancellationError {
            // Cancelled mid-unpack: the partial stays for the next enable, staging goes via defer.
            throw CancellationError()
        } catch {
            try? files.removeItem(at: partial)
            throw RecognizerInstallError.extractFailed
        }
        try Task.checkCancellation()
        let unpacked = staging.appendingPathComponent(RecognizerModel.directoryName, isDirectory: true)
        let complete = RecognizerModel.requiredFiles.allSatisfy {
            files.fileExists(atPath: unpacked.appendingPathComponent($0).path)
        }
        try? files.removeItem(at: partial)
        guard complete else { throw RecognizerInstallError.incomplete }
        try? files.removeItem(at: installDirectory)
        try files.moveItem(at: unpacked, to: installDirectory)
    }

    /// One download attempt into `partial`, with the error mapping and the size cap.
    private func fetch(
        into partial: URL,
        from offset: Int64,
        progress: @Sendable (RecognizerInstallProgress) -> Void
    ) async throws {
        let files = FileManager.default
        if offset == 0 {
            files.createFile(atPath: partial.path, contents: nil)
        }
        let limit = maxBytes
        do {
            try await downloader.download(
                from: RecognizerModel.downloadURL, to: partial, resumeFrom: offset
            ) { received, total in
                try Task.checkCancellation()
                if received > limit {
                    throw RecognizerInstallError.oversizedDownload
                }
                let fraction = total.flatMap { $0 > 0 ? min(1, Double(received) / Double($0)) : nil }
                progress(.downloading(fraction))
            }
        } catch is CancellationError {
            throw CancellationError()
        } catch let error as URLError where error.code == .cancelled {
            throw CancellationError()
        } catch RecognizerInstallError.oversizedDownload {
            try? files.removeItem(at: partial)
            throw RecognizerInstallError.oversizedDownload
        } catch let error as URLError where Self.isOffline(error) {
            throw RecognizerInstallError.offline
        } catch {
            throw RecognizerInstallError.downloadFailed
        }
    }

    private static func size(of url: URL) -> Int64 {
        (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int64) ?? 0
    }

    private static func isOffline(_ error: URLError) -> Bool {
        [.notConnectedToInternet, .networkConnectionLost, .cannotFindHost, .cannotConnectToHost,
         .dnsLookupFailed, .timedOut, .dataNotAllowed, .internationalRoamingOff].contains(error.code)
    }

    /// The SHA-256 of a file as lowercase hex, read in chunks so the 482 MB archive is never
    /// held in memory. Checks for cancellation at each chunk.
    static func hash(of url: URL) throws -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            try Task.checkCancellation()
            guard let chunk = try? handle.read(upToCount: 1 << 20), !chunk.isEmpty else { break }
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

/// `URLSession` with `Range` resume. A server that ignores the range restarts the file.
public struct URLSessionModelDownloader: ModelDownloading {
    /// Creates the downloader.
    public init() {}

    public func download(
        from url: URL,
        to partial: URL,
        resumeFrom offset: Int64,
        progress: @Sendable (Int64, Int64?) throws -> Void
    ) async throws {
        var request = URLRequest(url: url)
        if offset > 0 {
            request.setValue("bytes=\(offset)-", forHTTPHeaderField: "Range")
        }
        let (bytes, response) = try await URLSession.shared.bytes(for: request)
        guard let http = response as? HTTPURLResponse, (200 ... 299).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        // 206 continues the file; a plain 200 sends the whole body, so start over.
        let resumed = http.statusCode == 206 && offset > 0
        let handle = try FileHandle(forWritingTo: partial)
        defer { try? handle.close() }
        if resumed {
            try handle.seekToEnd()
        } else {
            try handle.truncate(atOffset: 0)
        }
        let base: Int64 = resumed ? offset : 0
        let total = response.expectedContentLength > 0 ? response.expectedContentLength + base : nil
        var received = base
        var buffer = Data()
        buffer.reserveCapacity(1 << 20)
        for try await byte in bytes {
            buffer.append(byte)
            if buffer.count >= 1 << 20 {
                try handle.write(contentsOf: buffer)
                received += Int64(buffer.count)
                buffer.removeAll(keepingCapacity: true)
                try progress(received, total)
            }
        }
        try handle.write(contentsOf: buffer)
        received += Int64(buffer.count)
        try progress(received, total)
    }
}
