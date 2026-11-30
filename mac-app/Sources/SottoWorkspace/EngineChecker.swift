// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import Supervisor

/// Runs a helper binary and returns what it printed, so the engine check never needs a
/// real process in the unit gate.
public protocol EngineProcessRunning: Sendable {
    /// Runs one executable to completion.
    ///
    /// - Parameters:
    ///   - executable: The binary to run.
    ///   - arguments: Its arguments.
    ///   - environment: Variables to set on top of the app's own environment.
    /// - Returns: Standard output and error combined, or nil when it could not run, did
    ///   not finish in time, or exited with a failure.
    func output(of executable: URL, arguments: [String], environment: [String: String]) async -> String?
}

/// The real runner: a short-lived child process with a hard timeout.
public struct FoundationEngineProcess: EngineProcessRunning {
    private let timeout: TimeInterval

    /// Creates a runner.
    ///
    /// - Parameter timeout: Seconds to wait before the process is terminated.
    public init(timeout: TimeInterval = 5) {
        self.timeout = timeout
    }

    public func output(
        of executable: URL, arguments: [String], environment: [String: String]
    ) async -> String? {
        let timeout = timeout
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .utility).async {
                let process = Process()
                process.executableURL = executable
                process.arguments = arguments
                process.environment = ProcessInfo.processInfo.environment
                    .merging(environment) { _, new in new }
                let pipe = Pipe()
                process.standardOutput = pipe
                process.standardError = pipe
                process.standardInput = FileHandle.nullDevice
                do {
                    try process.run()
                } catch {
                    continuation.resume(returning: nil)
                    return
                }
                let killer = DispatchWorkItem { process.terminate() }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                killer.cancel()
                guard process.terminationStatus == 0 else {
                    continuation.resume(returning: nil)
                    return
                }
                continuation.resume(returning: String(data: data, encoding: .utf8))
            }
        }
    }
}

/// Compares the model engine on this Mac with the version Sotto is tested with.
///
/// It only reads versions: `GET /api/version` from an engine that is already running, or
/// the binary's own `--version`. It never loads a model, pulls one, or calls a chat or
/// generate route, and every failure reads as `unknown` rather than as an error.
public struct EngineChecker: Sendable {
    /// Where the engine to read lives.
    public enum Source: Sendable {
        /// An outside instance Sotto adopted: ask it over HTTP, never launch anything.
        case adopted
        /// An engine Sotto would launch itself: run the binary's own `--version`.
        case launched
        /// First run, before anything is started: an engine that already answers wins,
        /// else the binary, else absent.
        case firstRun
    }

    private let transport: any HTTPTransport
    private let process: any EngineProcessRunning
    private let locator: ExecutableLocator
    private let authority: String
    private let pin: EngineVersion?

    /// Creates a checker.
    ///
    /// - Parameters:
    ///   - transport: The HTTP seam used for `GET /api/version`.
    ///   - process: Runs the binary's `--version`.
    ///   - locator: Finds `ollama` by the runner's own trusted-directory rule.
    ///   - authority: The engine's `host:port`.
    ///   - pin: The pinned version, or nil for a build with none.
    public init(
        transport: any HTTPTransport = URLSessionTransport(),
        process: any EngineProcessRunning = FoundationEngineProcess(),
        locator: ExecutableLocator = ExecutableLocator(),
        authority: String,
        pin: EngineVersion?
    ) {
        self.transport = transport
        self.process = process
        self.locator = locator
        self.authority = authority
        self.pin = pin
    }

    /// Reads the engine's version and compares it with the pin.
    ///
    /// - Parameter source: Which engine to read.
    public func check(_ source: Source) async -> EngineStatus {
        switch source {
        case .adopted:
            return await EngineStatus.assess(running: apiVersion(), pin: pin)
        case .launched:
            return await binaryStatus()
        case .firstRun:
            if let running = await apiVersion() {
                return EngineStatus.assess(running: running, pin: pin)
            }
            return await binaryStatus()
        }
    }

    private func binaryStatus() async -> EngineStatus {
        guard let binary = locator.locate("ollama") else {
            return .absent(pin: pin)
        }
        // The version command is a client call to the server at OLLAMA_HOST, so point it at
        // the address Sotto's own engine serves, not whatever else answers on the default.
        let output = await process.output(
            of: binary, arguments: ["--version"], environment: ["OLLAMA_HOST": authority]
        )
        let installed = output.flatMap { EngineVersion(parsingClientOutput: $0) }
        return EngineStatus.assess(installed: installed, pin: pin)
    }

    private func apiVersion() async -> EngineVersion? {
        guard let url = URL(string: "http://\(authority)/api/version") else {
            return nil
        }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 3
        guard let response = try? await transport.send(request), response.status == 200,
              let body = try? JSONDecoder().decode(VersionBody.self, from: response.body)
        else {
            return nil
        }
        return EngineVersion(parsing: body.version)
    }

    private struct VersionBody: Decodable {
        let version: String
    }
}
