// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// Downloads a model straight into the model engine, with no orchestrator in between.
///
/// The Models pane downloads through the orchestrator (`POST /v1/models/pull`). The first
/// run has to download before the brain is up, and that route also needs the sidecar's
/// peer identity, so the first run talks to the engine itself. A protocol so the unit gate
/// serves a scripted stream and never pulls anything.
public protocol EnginePulling: Sendable {
    /// Downloads a model, yielding progress as it arrives.
    ///
    /// The failure a download has is delivered inside the stream. The caller finishes a
    /// download only on the terminal `success` line: a stream that stops is a partial model.
    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error>
}

/// A refusal the engine explained in its own words.
struct EnginePullError: LocalizedError {
    let message: String

    var errorDescription: String? {
        message
    }
}

/// `EnginePulling` over Ollama's own `POST /api/pull`.
///
/// Ollama streams the same NDJSON objects the orchestrator forwards verbatim, so
/// `ModelPullProgress` decodes them unchanged, including a bare `{"error": ...}` line.
/// A pull only starts when `pull(_:)` is called; building the puller sends nothing.
public struct OllamaEnginePuller: EnginePulling {
    private let authority: String
    private let transport: any HTTPTransport

    /// Creates a puller.
    ///
    /// - Parameters:
    ///   - authority: The engine's `host:port`. Always Sotto's own engine address, never the
    ///     proxy, since the proxy fronts model traffic from the orchestrator, not downloads.
    ///   - transport: The HTTP seam.
    public init(authority: String, transport: any HTTPTransport = URLSessionTransport()) {
        self.authority = authority
        self.transport = transport
    }

    public func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await run(model, into: continuation)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func run(
        _ model: String,
        into continuation: AsyncThrowingStream<ModelPullProgress, Error>.Continuation
    ) async throws {
        guard let url = URL(string: "http://\(authority)/api/pull") else {
            throw URLError(.badURL)
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["model": model, "stream": true])
        let response = try await transport.stream(request)
        let decoder = JSONDecoder()
        guard response.status == 200 else {
            // Ollama explains a refusal (an unknown tag, say) as `{"error": "..."}`.
            for try await line in response.lines {
                let data = Data(line.trimmingCharacters(in: .whitespaces).utf8)
                let message = (try? decoder.decode(ModelPullProgress.self, from: data))?.error
                if let message, !message.isEmpty {
                    throw EnginePullError(message: message)
                }
            }
            throw URLError(.badServerResponse)
        }
        for try await line in response.lines {
            // Blank and unreadable lines are framing or a newer engine; the terminal line
            // the caller keys on is still ahead.
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty,
                  let progress = try? decoder.decode(ModelPullProgress.self, from: Data(trimmed.utf8))
            else {
                continue
            }
            continuation.yield(progress)
        }
    }
}
