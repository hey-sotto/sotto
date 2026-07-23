// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import Supervisor
import XCTest

/// Tests for the production probe's two real branches.
///
/// The HTTP branch runs against a stubbed `URLProtocol` rather than a live server, so the
/// success predicate (2xx, and only 2xx) is asserted without a port or a network. The
/// control branch runs against a real Unix socket that deliberately misbehaves, because
/// the failure that matters there is a sidecar that accepts a connection and then says
/// nothing: unbounded, that would wedge the supervisor's whole monitor loop.
final class ServiceHealthProbeTests: XCTestCase {
    override func tearDown() {
        StubURLProtocol.responder = nil
        super.tearDown()
    }

    private func probe(timeout: TimeInterval = 2) -> ServiceHealthProbe {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubURLProtocol.self]
        return ServiceHealthProbe(
            timeout: timeout,
            session: URLSession(configuration: configuration),
            sidecarStatus: SidecarControlStatus(clientVersion: "test", timeout: timeout)
        )
    }

    func testASuccessStatusIsHealthy() async throws {
        let url = try XCTUnwrap(URL(string: "http://127.0.0.1:8000/health"))
        StubURLProtocol.responder = { _ in (200, Data(#"{"status":"ok"}"#.utf8)) }

        let healthy = await probe().isHealthy(.http(url))

        XCTAssertTrue(healthy)
    }

    func testAServerErrorIsUnhealthy() async throws {
        // A service answering 503 is up and refusing to serve, which is the whole reason
        // a readiness probe exists rather than a liveness one.
        let url = try XCTUnwrap(URL(string: "http://127.0.0.1:8000/health"))
        StubURLProtocol.responder = { _ in (503, Data()) }

        let healthy = await probe().isHealthy(.http(url))

        XCTAssertFalse(healthy)
    }

    func testATransportFailureIsUnhealthyRatherThanAnError() async throws {
        // Nothing listening on the port is the ordinary "not up yet" case during startup
        // polling, so it must be a plain false, never a thrown error.
        let url = try XCTUnwrap(URL(string: "http://127.0.0.1:8000/health"))
        StubURLProtocol.responder = { _ in throw URLError(.cannotConnectToHost) }

        let healthy = await probe().isHealthy(.http(url))

        XCTAssertFalse(healthy)
    }

    func testAMissingControlSocketIsUnhealthy() async {
        let path = FileManager.default.temporaryDirectory
            .appendingPathComponent("sotto-absent-\(UUID().uuidString).sock").path

        let healthy = await probe().isHealthy(.control(socketPath: path))

        XCTAssertFalse(healthy)
    }

    func testASilentSidecarTimesOutInsteadOfHangingTheMonitorLoop() async throws {
        // The listener accepts the connection and then never replies. Without a deadline
        // this call never returns, `checkHealth()` never returns, and nothing in the fleet
        // is ever health-checked or restarted again.
        let listener = try SilentUnixListener()
        defer { listener.close() }

        let started = Date()
        let healthy = await probe(timeout: 0.3).isHealthy(.control(socketPath: listener.path))

        XCTAssertFalse(healthy)
        XCTAssertLessThan(Date().timeIntervalSince(started), 5, "the probe must not hang")
    }
}

/// A `URLProtocol` that answers every request from a closure, so the HTTP branch is
/// exercised with no server and no port.
final class StubURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var responder: (@Sendable (URLRequest) throws -> (Int, Data))?

    override static func canInit(with _: URLRequest) -> Bool {
        true
    }

    override static func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        guard let responder = Self.responder else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        do {
            let (status, body) = try responder(request)
            let response = HTTPURLResponse(
                url: request.url ?? URL(fileURLWithPath: "/"),
                statusCode: status,
                httpVersion: "HTTP/1.1",
                headerFields: nil
            )
            if let response {
                client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            }
            client?.urlProtocol(self, didLoad: body)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

/// A Unix socket that accepts connections and then says nothing, standing in for a
/// sidecar whose control loop is wedged.
final class SilentUnixListener {
    let path: String
    private let descriptor: Int32

    init() throws {
        path = FileManager.default.temporaryDirectory
            .appendingPathComponent("sotto-silent-\(UUID().uuidString).sock").path
        descriptor = socket(AF_UNIX, SOCK_STREAM, 0)
        guard descriptor >= 0 else {
            throw POSIXError(.EBADF)
        }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let pathBytes = Array(path.utf8)
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            raw.copyBytes(from: pathBytes.prefix(raw.count - 1))
        }
        let size = socklen_t(MemoryLayout<sockaddr_un>.size)
        let bound = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { rebound in
                bind(descriptor, rebound, size)
            }
        }
        guard bound == 0, listen(descriptor, 4) == 0 else {
            Darwin.close(descriptor)
            throw POSIXError(.EADDRINUSE)
        }
        // Accept in the background and then hold the connection open, replying to nothing.
        let accepting = descriptor
        DispatchQueue.global().async {
            var accepted: [Int32] = []
            while true {
                let client = accept(accepting, nil, nil)
                guard client >= 0 else {
                    accepted.forEach { Darwin.close($0) }
                    return
                }
                accepted.append(client)
            }
        }
    }

    func close() {
        Darwin.close(descriptor)
        try? FileManager.default.removeItem(atPath: path)
    }
}
