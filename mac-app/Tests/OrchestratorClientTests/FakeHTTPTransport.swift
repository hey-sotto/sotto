// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient

/// One scripted HTTP reply: the status the fake reports and the body it returns.
struct StubResponse: Sendable {
    let status: Int
    let body: Data

    /// A JSON body, which is what every orchestrator surface returns.
    static func json(_ json: String, status: Int = 200) -> StubResponse {
        StubResponse(status: status, body: Data(json.utf8))
    }

    /// An arbitrary (possibly non-JSON) body, for the malformed and gateway paths.
    static func body(_ text: String, status: Int) -> StubResponse {
        StubResponse(status: status, body: Data(text.utf8))
    }

    /// An empty body, as `DELETE /v1/chats/{id}` returns with its 204.
    static func empty(status: Int) -> StubResponse {
        StubResponse(status: status, body: Data())
    }
}

/// A scripted `HTTPTransport` that records what the client sent and replays queued
/// replies, so the client's request building and response decoding are testable with
/// no orchestrator, no sidecar, and no network.
actor FakeHTTPTransport: HTTPTransport {
    private var responses: [StubResponse]
    private var streams: [[String]]
    private let streamStatus: Int
    private let streamHeaders: [String: String]
    private let onStreamTerminated: @Sendable () -> Void
    private let paceStream: Bool
    private var recorded: [URLRequest] = []

    /// Creates a scripted transport.
    ///
    /// - Parameters:
    ///   - responses: Replies for `send`, in order.
    ///   - streams: Line scripts for `stream`, in order.
    ///   - streamStatus: The status every scripted stream reports.
    ///   - streamHeaders: The headers every scripted stream reports.
    ///   - paceStream: When true the producer yields one line per scheduling turn
    ///     instead of buffering the script, so a consumer that walks away actually
    ///     leaves lines unproduced and the teardown path is observable.
    ///   - onStreamTerminated: Called when a scripted stream terminates, so a test
    ///     can prove abandoning the turn tears the HTTP read down.
    init(
        responses: [StubResponse] = [],
        streams: [[String]] = [],
        streamStatus: Int = 200,
        streamHeaders: [String: String] = [:],
        paceStream: Bool = false,
        onStreamTerminated: @escaping @Sendable () -> Void = {}
    ) {
        self.responses = responses
        self.streams = streams
        self.streamStatus = streamStatus
        self.streamHeaders = streamHeaders
        self.paceStream = paceStream
        self.onStreamTerminated = onStreamTerminated
    }

    /// The requests the client issued, in order.
    func requests() -> [URLRequest] {
        recorded
    }

    func send(_ request: URLRequest) async throws -> HTTPBodyResponse {
        recorded.append(request)
        guard !responses.isEmpty else {
            throw OrchestratorError.transport("the fake transport ran out of scripted responses")
        }
        let next = responses.removeFirst()
        return HTTPBodyResponse(status: next.status, body: next.body)
    }

    func stream(_ request: URLRequest) async throws -> HTTPLineStream {
        recorded.append(request)
        guard !streams.isEmpty else {
            throw OrchestratorError.transport("the fake transport ran out of scripted streams")
        }
        let lines = streams.removeFirst()
        let paced = paceStream
        let terminated = onStreamTerminated
        return HTTPLineStream(
            status: streamStatus,
            headers: streamHeaders,
            lines: AsyncThrowingStream { continuation in
                guard paced else {
                    for line in lines {
                        continuation.yield(line)
                    }
                    continuation.finish()
                    return
                }
                let task = Task {
                    for line in lines {
                        // One line per scheduling turn: a consumer that stops
                        // iterating leaves the rest of the script unproduced.
                        await Task.yield()
                        if Task.isCancelled {
                            return
                        }
                        continuation.yield(line)
                    }
                    continuation.finish()
                }
                continuation.onTermination = { _ in
                    task.cancel()
                    terminated()
                }
            }
        )
    }
}
