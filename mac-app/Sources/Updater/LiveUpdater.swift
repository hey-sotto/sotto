// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// `UpdateTransport` over `URLSession`.
///
/// The session is ephemeral and sends no cookies or credentials: an update check is a
/// plain GET of a static file, and it must not be a place where anything about this
/// install leaks out. The download is bounded by the length the feed published, so a
/// host that answers with an endless body cannot exhaust memory.
public struct URLSessionUpdateTransport: UpdateTransport {
    private let session: URLSession

    /// Creates the transport.
    ///
    /// Arguments:
    ///     session: The session to use; the default is ephemeral and cookie-free.
    public init(session: URLSession = URLSessionUpdateTransport.makeSession()) {
        self.session = session
    }

    /// A session that keeps no cache, cookies, or credentials.
    public static func makeSession() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieAcceptPolicy = .never
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.timeoutIntervalForRequest = 30
        return URLSession(configuration: configuration)
    }

    public func data(from url: URL) async throws -> Data {
        let (data, response) = try await session.data(from: url)
        try Self.checkOK(response)
        return data
    }

    public func download(
        from url: URL,
        expectedLength: Int64,
        progress: @escaping @Sendable (Double) -> Void
    ) async throws -> Data {
        let (stream, response) = try await session.bytes(from: url)
        try Self.checkOK(response)

        var received = Data()
        // Reserve for the transfer, but never trust the feed's number with the
        // allocator: an absurd length is refused by the parser, and anything that got
        // past it grows the buffer the ordinary way instead of reserving it up front.
        received.reserveCapacity(Int(min(max(0, expectedLength), 64 << 20)))
        var lastReported = 0.0
        for try await byte in stream {
            received.append(byte)
            if Int64(received.count) > expectedLength {
                throw UpdateError.lengthMismatch
            }
            let fraction = expectedLength > 0 ? Double(received.count) / Double(expectedLength) : 0
            // Reporting every byte would be a progress update per byte; a percent is
            // finer than the bar can show.
            if fraction - lastReported >= 0.01 {
                lastReported = fraction
                progress(fraction)
            }
        }
        progress(1)
        return received
    }

    /// Throws unless the response is an HTTP 2xx.
    private static func checkOK(_ response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse else {
            return
        }
        guard (200 ... 299).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
    }
}

/// `CommandRunner` over `Process`.
public struct ProcessCommandRunner: CommandRunner {
    /// Creates the runner.
    public init() {}

    public func run(_ executable: String, _ arguments: [String]) async throws -> CommandResult {
        try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                let pipe = Pipe()
                process.executableURL = URL(fileURLWithPath: executable)
                process.arguments = arguments
                process.standardOutput = pipe
                process.standardError = FileHandle.nullDevice
                do {
                    try process.run()
                    // Drain before waiting: a full pipe buffer would otherwise block the
                    // child forever while this side waits for it to exit.
                    let output = pipe.fileHandleForReading.readDataToEndOfFile()
                    process.waitUntilExit()
                    continuation.resume(
                        returning: CommandResult(status: process.terminationStatus, standardOutput: output)
                    )
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    public func spawn(_ executable: String, _ arguments: [String]) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
    }
}

/// Builds the real updater for the running bundle, or nothing when this build has no
/// feed configured.
///
/// A locally built `make package` bundle carries no `SOTTOUpdateFeedURL`, so it gets no
/// updater at all and the Settings surface says so. That is deliberate: the feed and
/// the signing key belong to whoever publishes the releases, and Sotto never falls back
/// to somebody else's.
public enum LiveUpdater {
    /// The update service for a bundle, or nil when it is not configured for updates.
    ///
    /// Arguments:
    ///     bundle: The app bundle; `.main` in the app.
    ///
    /// Returns: The service, or nil.
    public static func makeService(bundle: Bundle = .main) -> UpdateService? {
        guard let info = bundle.infoDictionary,
              let configuration = UpdaterConfiguration(infoDictionary: info),
              let versionText = info["CFBundleShortVersionString"] as? String,
              let currentVersion = AppVersion(versionText),
              let bundleIdentifier = bundle.bundleIdentifier
        else {
            return nil
        }
        let staging = FileManager.default.temporaryDirectory
            .appendingPathComponent("\(bundleIdentifier).updates", isDirectory: true)
        let installer = DiskImageInstaller(
            installedAppURL: bundle.bundleURL,
            bundleIdentifier: bundleIdentifier,
            runner: ProcessCommandRunner(),
            stagingDirectory: staging,
            processIdentifier: ProcessInfo.processInfo.processIdentifier
        )
        return SottoUpdateService(
            configuration: configuration,
            currentVersion: currentVersion,
            systemVersion: systemVersion(),
            transport: URLSessionUpdateTransport(),
            installer: installer,
            stagingDirectory: staging
        )
    }

    /// The running macOS version.
    public static func systemVersion() -> AppVersion {
        let version = ProcessInfo.processInfo.operatingSystemVersion
        return AppVersion("\(version.majorVersion).\(version.minorVersion).\(version.patchVersion)")
            ?? AppVersion("0")!
    }
}
