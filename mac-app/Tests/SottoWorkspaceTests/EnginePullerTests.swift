// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// A scripted transport. It serves lines and records requests; it never opens a socket.
private final class PullTransport: HTTPTransport, @unchecked Sendable {
    var status = 200
    var lines: [String] = []
    var failure: Error?
    private(set) var requests: [URLRequest] = []

    func send(_: URLRequest) async throws -> HTTPBodyResponse {
        throw URLError(.unsupportedURL)
    }

    func stream(_ request: URLRequest) async throws -> HTTPLineStream {
        requests.append(request)
        if let failure {
            throw failure
        }
        let lines = lines
        return HTTPLineStream(status: status, lines: AsyncThrowingStream { continuation in
            for line in lines {
                continuation.yield(line)
            }
            continuation.finish()
        })
    }
}

@Suite("Engine puller")
struct EnginePullerTests {
    private func collect(_ puller: OllamaEnginePuller, _ tag: String) async throws -> [ModelPullProgress] {
        var all: [ModelPullProgress] = []
        for try await progress in puller.pull(tag) {
            all.append(progress)
        }
        return all
    }

    @Test("it asks the engine's own pull route, streaming, for the named model")
    func requestShape() async throws {
        let transport = PullTransport()
        transport.lines = [#"{"status":"success"}"#]
        let puller = OllamaEnginePuller(authority: "127.0.0.1:4321", transport: transport)

        _ = try await collect(puller, "fake-model:1b")

        let request = try #require(transport.requests.first)
        #expect(request.httpMethod == "POST")
        #expect(request.url?.absoluteString == "http://127.0.0.1:4321/api/pull")
        let body = try JSONSerialization.jsonObject(with: #require(request.httpBody)) as? [String: Any]
        #expect(body?["model"] as? String == "fake-model:1b")
        #expect(body?["stream"] as? Bool == true)
    }

    @Test("progress lines, a bare error line, and the terminal success all decode")
    func decodesLines() async throws {
        let transport = PullTransport()
        transport.lines = [
            #"{"status":"pulling manifest"}"#,
            "",
            "garbage from a newer engine",
            #"{"status":"pulling abc","total":100,"completed":40}"#,
            #"{"error":"disk full"}"#,
            #"{"status":"success"}"#,
        ]
        let puller = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)

        let all = try await collect(puller, "fake-model:1b")

        #expect(all.map(\.status).contains("pulling manifest"))
        #expect(all.contains { $0.completed == 40 && $0.total == 100 })
        #expect(all.contains { $0.error == "disk full" })
        #expect(all.last?.isComplete == true)
    }

    @Test("a non-200 answer fails the stream rather than ending it quietly")
    func nonOKFails() async {
        let transport = PullTransport()
        transport.status = 500
        transport.lines = [#"{"error":"nope"}"#]
        let puller = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)

        await #expect(throws: (any Error).self) {
            _ = try await collect(puller, "fake-model:1b")
        }
    }

    @Test("a non-200 answer carries the engine's own error text")
    func nonOKKeepsMessage() async {
        let transport = PullTransport()
        transport.status = 404
        transport.lines = [#"{"error":"pull model manifest: file does not exist"}"#]
        let puller = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)

        do {
            _ = try await collect(puller, "fake-model:1b")
            Issue.record("expected a failure")
        } catch {
            #expect("\(error.localizedDescription)".contains("file does not exist"))
        }
    }

    @Test("a non-200 answer with no readable body still fails")
    func nonOKWithoutBody() async {
        let transport = PullTransport()
        transport.status = 502
        transport.lines = ["<html>bad gateway</html>"]
        let puller = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)

        await #expect(throws: (any Error).self) {
            _ = try await collect(puller, "fake-model:1b")
        }
    }

    @Test("an unreachable engine fails the stream")
    func unreachableFails() async {
        let transport = PullTransport()
        transport.failure = URLError(.cannotConnectToHost)
        let puller = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)

        await #expect(throws: (any Error).self) {
            _ = try await collect(puller, "fake-model:1b")
        }
    }

    @Test("building the puller sends nothing")
    func constructionIsInert() {
        let transport = PullTransport()
        _ = OllamaEnginePuller(authority: "127.0.0.1:1", transport: transport)
        #expect(transport.requests.isEmpty)
    }
}
