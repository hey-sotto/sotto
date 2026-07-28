// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The mac-app's client for the orchestrator data plane: HTTP for the management
/// surface, Server-Sent Events for a streamed turn.
///
/// It covers the two contracts the brain surfaces are built on: the projects, chats,
/// and messages REST surface of `docs/specs/data-and-rest.md` section 4, and the
/// OpenAI-compatible completion surface of `docs/specs/api.md` sections 5 and 8.
///
/// **Where the bytes go.** The mac-app and the orchestrator are the same machine, so
/// this talks to the orchestrator's loopback HTTP port directly. The `sotto/data/1`
/// ALPN carries the *phone* across the network: the Mac sidecar runs in listen mode
/// and its `tunnel.open` is dialer-only (`docs/specs/transport.md` section 2.6), so
/// there is no local tunnel for the mac-app to ride and adding one would only route
/// loopback traffic through iroh and back. What the mac-app does take from the
/// transport is its identity: `SidecarPeerIdentity` reads the Mac's own EndpointId
/// from the sidecar and every request carries it in `X-Sotto-Peer`, so the
/// orchestrator's fail-closed peer check stays armed for every other local process.
///
/// The `HTTPTransport` seam keeps all of this testable: the unit gate drives the
/// whole client against scripted responses with no orchestrator and no network.
public actor OrchestratorClient {
    // Internal rather than private: the REST and completion surfaces live in their
    // own extension files, which `private` would shut out.
    let endpoint: OrchestratorEndpoint
    let peer: PeerIdentityProvider
    let transport: HTTPTransport
    let decoder = JSONDecoder()
    let encoder = JSONEncoder()

    /// Creates a client.
    ///
    /// - Parameters:
    ///   - endpoint: Where the orchestrator listens. Defaults to loopback.
    ///   - peer: Supplies the `X-Sotto-Peer` value.
    ///   - transport: The HTTP seam. Defaults to `URLSession`.
    public init(
        endpoint: OrchestratorEndpoint = OrchestratorEndpoint(),
        peer: PeerIdentityProvider,
        transport: HTTPTransport = URLSessionTransport()
    ) {
        self.endpoint = endpoint
        self.peer = peer
        self.transport = transport
    }

    // MARK: - Health

    /// Reports service liveness and version (`GET /health`).
    ///
    /// Liveness only: it never calls the model backend, so it answers even when the
    /// engine is down. It is also the one call that does not stamp the peer header,
    /// because the probe paths are exempt from the orchestrator's peer check and a
    /// liveness answer must not depend on the sidecar being up.
    public func health() async throws -> HealthStatus {
        try await get(path: "/health", stampsPeer: false)
    }

    // MARK: - Request plumbing

    /// The absolute path of one versioned API route.
    nonisolated func apiPath(_ suffix: String) -> String {
        OrchestratorConstants.apiPrefix + suffix
    }

    /// The shared `limit` and `cursor` query items of every list endpoint.
    nonisolated func pageQuery(limit: Int, cursor: String?) -> [URLQueryItem] {
        var query = [URLQueryItem(name: "limit", value: String(limit))]
        if let cursor {
            query.append(URLQueryItem(name: "cursor", value: cursor))
        }
        return query
    }

    /// Issues a GET and decodes its body.
    func get<Response: Decodable>(
        path: String,
        query: [URLQueryItem] = [],
        stampsPeer: Bool = true
    ) async throws -> Response {
        let request = try await makeRequest(
            method: "GET",
            path: path,
            query: query,
            stampsPeer: stampsPeer
        )
        return try await perform(request)
    }

    /// Issues a request with a JSON body and decodes the response.
    func send<Response: Decodable>(
        method: String,
        path: String,
        body: some Encodable
    ) async throws -> Response {
        let request = try await makeRequest(method: method, path: path, body: body)
        return try await perform(request)
    }

    /// Sends a request, maps a failure onto the error envelope, and decodes a success.
    func perform<Response: Decodable>(_ request: URLRequest) async throws -> Response {
        let response = try await transport.send(request)
        guard (200 ..< 300).contains(response.status) else {
            throw OrchestratorError.fromResponse(status: response.status, body: response.body)
        }
        do {
            return try decoder.decode(Response.self, from: response.body)
        } catch {
            throw OrchestratorError.malformedResponse(String(describing: error))
        }
    }

    /// Builds a request: URL, method, peer header, and optional JSON body.
    ///
    /// - Parameter stampsPeer: Whether to resolve and stamp the peer identity. The
    ///   probe endpoints are exempt from the orchestrator's peer check, so stamping
    ///   them would couple "is the brain up" to "is the sidecar up" and report a
    ///   healthy orchestrator as down whenever the sidecar is stopped.
    func makeRequest(
        method: String,
        path: String,
        query: [URLQueryItem] = [],
        // `Never` is uninhabited and already `Encodable`, so `Optional<Never>.none`
        // is the "no body" sentinel: one signature serves the body and bodyless
        // calls without an overload pair.
        body: (some Encodable)? = Never?.none,
        accept: String = "application/json",
        stampsPeer: Bool = true
    ) async throws -> URLRequest {
        var request = try URLRequest(url: endpoint.url(path: path, query: query))
        request.httpMethod = method
        request.setValue(accept, forHTTPHeaderField: "Accept")
        if stampsPeer {
            try await request.setValue(peerIdentity(), forHTTPHeaderField: OrchestratorConstants.peerHeader)
        }
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            do {
                request.httpBody = try encoder.encode(body)
            } catch {
                throw OrchestratorError.transport("could not encode the request body: \(error)")
            }
        }
        return request
    }

    /// Resolves the peer identity, reporting a provider failure as a transport error.
    ///
    /// The provider reaches the sidecar, whose errors are `SidecarError`. Wrapping
    /// them here means every failure a caller can see from this client is an
    /// `OrchestratorError`, so one catch covers the whole surface.
    func peerIdentity() async throws -> String {
        do {
            return try await peer.peerIdentity()
        } catch let error as OrchestratorError {
            throw error
        } catch {
            throw OrchestratorError.transport("could not resolve the peer identity: \(error)")
        }
    }

    /// Drains a line stream into one body, for decoding a failed response's envelope.
    func collect(_ lines: AsyncThrowingStream<String, Error>) async throws -> Data {
        var joined: [String] = []
        for try await line in lines {
            joined.append(line)
        }
        return Data(joined.joined(separator: "\n").utf8)
    }
}
