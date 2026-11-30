// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Supervisor
import Testing

/// Answers `GET /api/version` from a script and records every URL it was asked for, so a
/// test can prove the check never reached a model route.
private final class VersionTransport: HTTPTransport, @unchecked Sendable {
    enum Reply {
        case version(String)
        case body(String)
        case status(Int)
        case failure
    }

    private let reply: Reply
    private(set) var urls: [URL] = []

    init(_ reply: Reply) {
        self.reply = reply
    }

    func send(_ request: URLRequest) async throws -> HTTPBodyResponse {
        if let url = request.url {
            urls.append(url)
        }
        switch reply {
        case let .version(version):
            return HTTPBodyResponse(status: 200, body: Data(#"{"version": "\#(version)"}"#.utf8))
        case let .body(text):
            return HTTPBodyResponse(status: 200, body: Data(text.utf8))
        case let .status(code):
            return HTTPBodyResponse(status: code, body: Data())
        case .failure:
            throw URLError(.cannotConnectToHost)
        }
    }

    func stream(_: URLRequest) async throws -> HTTPLineStream {
        throw URLError(.unsupportedURL)
    }
}

private final class FakeProcess: EngineProcessRunning, @unchecked Sendable {
    let output: String?
    private(set) var calls: [(URL, [String])] = []
    private(set) var environments: [[String: String]] = []

    init(output: String?) {
        self.output = output
    }

    func output(of executable: URL, arguments: [String], environment: [String: String]) async -> String? {
        calls.append((executable, arguments))
        environments.append(environment)
        return output
    }
}

@Suite("Engine checker")
struct EngineCheckerTests {
    private let pin = EngineVersion(text: "9.9.9")

    private func makeChecker(
        transport: VersionTransport = VersionTransport(.failure),
        process: FakeProcess = FakeProcess(output: nil),
        installed: Bool = true,
        pin: EngineVersion? = EngineVersion(text: "9.9.9")
    ) throws -> (checker: EngineChecker, cleanup: URL) {
        let directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-engine-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if installed {
            let path = directory.appendingPathComponent("ollama")
            try Data().write(to: path)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: path.path)
        }
        let checker = EngineChecker(
            transport: transport,
            process: process,
            locator: ExecutableLocator(trustedDirectories: [directory]),
            authority: "127.0.0.1:1",
            pin: pin
        )
        return (checker, directory)
    }

    @Test("an adopted engine at the pin matches, read from /api/version only")
    func adoptedMatches() async throws {
        let transport = VersionTransport(.version("9.9.9"))
        let (checker, dir) = try makeChecker(transport: transport)
        defer { try? FileManager.default.removeItem(at: dir) }

        #expect(await checker.check(.adopted) == .matches)
        #expect(transport.urls.map(\.absoluteString) == ["http://127.0.0.1:1/api/version"])
    }

    @Test("an adopted engine that differs is a note")
    func adoptedDiffers() async throws {
        let (checker, dir) = try makeChecker(transport: VersionTransport(.version("9.9.0")))
        defer { try? FileManager.default.removeItem(at: dir) }

        #expect(await checker.check(.adopted) == .differs(running: EngineVersion(text: "9.9.0"), pinned: pin))
    }

    @Test("an adopted engine that cannot be read is unknown, never a warning")
    func adoptedUnknown() async throws {
        for reply in [VersionTransport.Reply.failure, .status(500), .body("{}"), .body("nope")] {
            let (checker, dir) = try makeChecker(transport: VersionTransport(reply))
            defer { try? FileManager.default.removeItem(at: dir) }
            let status = await checker.check(.adopted)
            #expect(status == .unknown)
            #expect(status.note == nil)
        }
    }

    @Test("an engine Sotto launches is read from the binary's own --version")
    func managedUsesBinary() async throws {
        let transport = VersionTransport(.version("1.1.1"))
        let process = FakeProcess(output: "ollama version is 9.9.9\n")
        let (checker, dir) = try makeChecker(transport: transport, process: process)
        defer { try? FileManager.default.removeItem(at: dir) }

        #expect(await checker.check(.launched) == .matches)
        #expect(process.calls.map(\.1) == [["--version"]])
        #expect(process.calls.first?.0.lastPathComponent == "ollama")
        #expect(transport.urls.isEmpty)
    }

    @Test("the binary is asked at Sotto's own address, so a foreign server cannot answer for it")
    func childGetsOllamaHost() async throws {
        let process = FakeProcess(output: "ollama version is 9.9.9\n")
        let (checker, dir) = try makeChecker(process: process)
        defer { try? FileManager.default.removeItem(at: dir) }

        _ = await checker.check(.launched)
        #expect(process.environments.first?["OLLAMA_HOST"] == "127.0.0.1:1")
    }

    @Test("a foreign server's version in the output is ignored for the binary")
    func clientVersionWins() async throws {
        let process = FakeProcess(output: "ollama version is 9.9.0\nWarning: client version is 9.9.9\n")
        let (checker, dir) = try makeChecker(process: process)
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(await checker.check(.launched) == .matches)
    }

    @Test("a launched engine with unparseable output is unknown")
    func managedUnparseable() async throws {
        let (checker, dir) = try makeChecker(process: FakeProcess(output: "boom"))
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(await checker.check(.launched) == .unknown)
    }

    @Test("no ollama binary is absent, and the process is never run")
    func absent() async throws {
        let process = FakeProcess(output: "ollama version is 9.9.9")
        let (checker, dir) = try makeChecker(process: process, installed: false)
        defer { try? FileManager.default.removeItem(at: dir) }

        #expect(await checker.check(.launched) == .absent(pinned: pin))
        #expect(process.calls.isEmpty)
    }

    @Test("first run prefers an engine that already answers")
    func firstRunRunning() async throws {
        let process = FakeProcess(output: "ollama version is 1.0.0")
        let (checker, dir) = try makeChecker(transport: VersionTransport(.version("9.9.9")), process: process)
        defer { try? FileManager.default.removeItem(at: dir) }

        #expect(await checker.check(.firstRun) == .matches)
        #expect(process.calls.isEmpty)
    }

    @Test("first run falls back to the binary, then to absent")
    func firstRunFallback() async throws {
        let (withBinary, dirA) = try makeChecker(process: FakeProcess(output: "ollama version is 9.9.0"))
        defer { try? FileManager.default.removeItem(at: dirA) }
        let installed = EngineVersion(text: "9.9.0")
        #expect(await withBinary.check(.firstRun) == .differsInstalled(installed: installed, pinned: pin))

        let (without, dirB) = try makeChecker(installed: false)
        defer { try? FileManager.default.removeItem(at: dirB) }
        #expect(await without.check(.firstRun) == .absent(pinned: pin))
    }

    @Test("with no pin nothing is ever said")
    func noPin() async throws {
        let (checker, dir) = try makeChecker(transport: VersionTransport(.version("1.2.3")), pin: nil)
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(await checker.check(.adopted) == .unpinned)
    }
}
