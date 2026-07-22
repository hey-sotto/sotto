// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A complete HTTP response: the status, the headers, and the whole body.
public struct HTTPBodyResponse: Sendable {
    /// The HTTP status code.
    public let status: Int
    /// The response headers, keyed lowercase so lookup is case-insensitive.
    public let headers: [String: String]
    /// The full response body.
    public let body: Data

    /// Creates a response value.
    public init(status: Int, headers: [String: String] = [:], body: Data) {
        self.status = status
        self.headers = normalizeHeaders(headers)
        self.body = body
    }

    /// The value of one header, matched without regard to case.
    public func header(_ name: String) -> String? {
        headers[name.lowercased()]
    }
}

/// Lowercases header names so a lookup never depends on the casing a server chose.
func normalizeHeaders(_ headers: [String: String]) -> [String: String] {
    Dictionary(headers.map { ($0.key.lowercased(), $0.value) }, uniquingKeysWith: { _, last in last })
}

/// A streaming HTTP response: the status and the response body as lines.
///
/// Lines, not bytes, because every streaming surface the orchestrator exposes is
/// line-oriented Server-Sent Events (`docs/specs/api.md` section 8).
public struct HTTPLineStream: Sendable {
    /// The HTTP status code, available before the body is consumed.
    public let status: Int
    /// The response headers, which arrive before the first event. This is the only
    /// channel the streamed completion has for the echoed routing ids (api.md 7.4).
    public let headers: [String: String]
    /// The response body, one element per line, without line terminators.
    public let lines: AsyncThrowingStream<String, Error>

    /// Creates a streaming response value.
    public init(
        status: Int,
        headers: [String: String] = [:],
        lines: AsyncThrowingStream<String, Error>
    ) {
        self.status = status
        self.headers = normalizeHeaders(headers)
        self.lines = lines
    }

    /// The value of one header, matched without regard to case.
    public func header(_ name: String) -> String? {
        headers[name.lowercased()]
    }
}

/// The HTTP seam the client is built on.
///
/// Splitting this out means the client's request building, response decoding, and
/// SSE handling are all testable against a scripted double, with no orchestrator, no
/// sidecar, and no network in the unit gate.
public protocol HTTPTransport: Sendable {
    /// Issues a request and returns its complete response.
    func send(_ request: URLRequest) async throws -> HTTPBodyResponse

    /// Issues a request and returns its response body as a line stream.
    func stream(_ request: URLRequest) async throws -> HTTPLineStream
}

/// The production `HTTPTransport`, backed by `URLSession`.
///
/// The session is configured for a long-lived streaming turn: no resource timeout,
/// because a voice or long-completion turn legitimately outlives the default, and no
/// caching, because every orchestrator surface is live state.
public struct URLSessionTransport: HTTPTransport {
    private let session: URLSession

    /// Creates a transport over a session.
    ///
    /// - Parameter session: The session to use. Defaults to a non-caching session
    ///   with no resource timeout.
    public init(session: URLSession = URLSessionTransport.makeSession()) {
        self.session = session
    }

    /// Builds the default session: ephemeral, uncached, and patient with streams.
    public static func makeSession() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        configuration.urlCache = nil
        // A streamed turn is bounded by the model, not by a wall clock; only the
        // per-response gap between bytes is worth a timeout.
        configuration.timeoutIntervalForRequest = 120
        configuration.timeoutIntervalForResource = .infinity
        return URLSession(configuration: configuration)
    }

    public func send(_ request: URLRequest) async throws -> HTTPBodyResponse {
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                throw OrchestratorError.transport("response was not HTTP")
            }
            return HTTPBodyResponse(status: http.statusCode, headers: stringHeaders(http), body: data)
        } catch let error as OrchestratorError {
            throw error
        } catch {
            throw OrchestratorError.transport(String(describing: error))
        }
    }

    public func stream(_ request: URLRequest) async throws -> HTTPLineStream {
        let bytes: URLSession.AsyncBytes
        let response: URLResponse
        do {
            (bytes, response) = try await session.bytes(for: request)
        } catch {
            throw OrchestratorError.transport(String(describing: error))
        }
        guard let http = response as? HTTPURLResponse else {
            throw OrchestratorError.transport("response was not HTTP")
        }
        return HTTPLineStream(
            status: http.statusCode,
            headers: stringHeaders(http),
            lines: AsyncThrowingStream { continuation in
                let task = Task {
                    do {
                        for try await line in bytes.lines {
                            continuation.yield(line)
                        }
                        continuation.finish()
                    } catch {
                        continuation.finish(throwing: OrchestratorError.transport(String(describing: error)))
                    }
                }
                // Abandoning the stream (a cancelled turn) must tear the HTTP read
                // down too, or the connection would be held until the model stops.
                continuation.onTermination = { _ in task.cancel() }
            }
        )
    }
}

/// Renders an `HTTPURLResponse`'s headers as a plain string dictionary.
private func stringHeaders(_ response: HTTPURLResponse) -> [String: String] {
    var headers: [String: String] = [:]
    for (key, value) in response.allHeaderFields {
        guard let name = key as? String, let text = value as? String else {
            continue
        }
        headers[name] = text
    }
    return headers
}
