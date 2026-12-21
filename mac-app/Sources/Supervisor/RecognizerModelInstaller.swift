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
    ///   - progress: Called with bytes received so far and the total, when known.
    func download(
        from url: URL,
        to partial: URL,
        resumeFrom offset: Int64,
        progress: @Sendable (Int64, Int64?) -> Void
    ) async throws
}

/// Unpacks a `.tar.bz2`. A seam so the flow is testable without the 482 MB archive.
public protocol ArchiveExtracting: Sendable {
    /// Unpacks `archive` into `directory`.
    func extract(archive: URL, into directory: URL) throws
}

/// Installs the recognizer model: download, verify, then unpack.
///
/// The hash is checked on the finished archive before a single byte is extracted. A mismatch
/// deletes the archive and its partial file, so the next try starts clean and a bad file is
/// never kept. The unpack goes to a staging folder and moves into place only when every
/// required file is there, so a half-installed model is never visible to the service.
public struct RecognizerModelInstaller: Sendable {
    private let supportDirectory: URL
    private let sha256: String
    private let downloader: ModelDownloading
    private let extractor: ArchiveExtracting

    /// Creates an installer.
    ///
    /// - Parameters:
    ///   - supportDirectory: Where the model folder is created. Defaults to the app's own.
    ///   - sha256: The archive hash to require. Defaults to the pinned one.
    ///   - downloader: How bytes are fetched. Defaults to `URLSession` with resume.
    ///   - extractor: How the archive is unpacked. Defaults to `/usr/bin/tar`.
    public init(
        supportDirectory: URL = RecognizerModel.supportDirectory,
        sha256: String = RecognizerModel.sha256,
        downloader: ModelDownloading = URLSessionModelDownloader(),
        extractor: ArchiveExtracting = TarArchiveExtractor()
    ) {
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

    /// Deletes the installed model.
    public func remove() {
        try? FileManager.default.removeItem(at: installDirectory)
    }

    /// Downloads, verifies and unpacks the model. Does nothing when it is installed.
    ///
    /// - Parameter progress: Called as the install moves along.
    /// - Throws: `RecognizerInstallError`.
    public func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws {
        if isInstalled {
            return
        }
        let files = FileManager.default
        try files.createDirectory(at: supportDirectory, withIntermediateDirectories: true)
        let partial = supportDirectory.appendingPathComponent("\(RecognizerModel.archiveName).part")
        let offset = (try? files.attributesOfItem(atPath: partial.path)[.size] as? Int64) ?? 0
        if offset == 0 {
            files.createFile(atPath: partial.path, contents: nil)
        }

        do {
            try await downloader.download(
                from: RecognizerModel.downloadURL, to: partial, resumeFrom: offset
            ) { received, total in
                let fraction = total.flatMap { $0 > 0 ? min(1, Double(received) / Double($0)) : nil }
                progress(.downloading(fraction))
            }
        } catch is CancellationError {
            throw CancellationError()
        } catch let error as URLError where Self.isOffline(error) {
            throw RecognizerInstallError.offline
        } catch {
            throw RecognizerInstallError.downloadFailed
        }

        progress(.verifying)
        guard let digest = Self.hash(of: partial), digest == sha256.lowercased() else {
            try? files.removeItem(at: partial)
            throw RecognizerInstallError.checksumMismatch
        }

        progress(.extracting)
        let staging = supportDirectory.appendingPathComponent(".staging-\(UUID().uuidString)", isDirectory: true)
        defer { try? files.removeItem(at: staging) }
        do {
            try files.createDirectory(at: staging, withIntermediateDirectories: true)
            try extractor.extract(archive: partial, into: staging)
        } catch {
            try? files.removeItem(at: partial)
            throw RecognizerInstallError.extractFailed
        }
        let unpacked = staging.appendingPathComponent(RecognizerModel.directoryName, isDirectory: true)
        let complete = RecognizerModel.requiredFiles.allSatisfy {
            files.fileExists(atPath: unpacked.appendingPathComponent($0).path)
        }
        try? files.removeItem(at: partial)
        guard complete else { throw RecognizerInstallError.incomplete }
        try? files.removeItem(at: installDirectory)
        try files.moveItem(at: unpacked, to: installDirectory)
    }

    private static func isOffline(_ error: URLError) -> Bool {
        [.notConnectedToInternet, .networkConnectionLost, .cannotFindHost, .cannotConnectToHost,
         .dnsLookupFailed, .timedOut, .dataNotAllowed, .internationalRoamingOff].contains(error.code)
    }

    /// The SHA-256 of a file as lowercase hex, read in chunks so the 482 MB archive is never
    /// held in memory.
    static func hash(of url: URL) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try? handle.read(upToCount: 1 << 20), !chunk.isEmpty {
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
        progress: @Sendable (Int64, Int64?) -> Void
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
                progress(received, total)
            }
        }
        try handle.write(contentsOf: buffer)
        received += Int64(buffer.count)
        progress(received, total)
    }
}

/// Unpacks with the system `tar`, which reads bzip2.
public struct TarArchiveExtractor: ArchiveExtracting {
    /// Creates the extractor.
    public init() {}

    public func extract(archive: URL, into directory: URL) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        process.arguments = ["-xjf", archive.path, "-C", directory.path]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw RecognizerInstallError.extractFailed }
    }
}
