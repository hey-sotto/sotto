// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import TransportClient

/// How the supervisor decides a service is ready, not merely alive.
///
/// Liveness answers "is the process there", which is the weaker question: an
/// orchestrator wedged before it bound its port, or a sidecar whose iroh endpoint never
/// came up, are both alive and both useless. Every service in the default fleet
/// therefore carries a real check; `.liveness` remains in the vocabulary for an
/// operator-defined spec that genuinely has no readiness surface.
public enum ReadinessCheck: Sendable, Equatable {
    /// No readiness surface: an alive process is treated as ready.
    case liveness
    /// An HTTP endpoint that answers a success status once the service can serve.
    case http(URL)
    /// The sidecar's local control socket, asked for `status` (transport.md 2.6).
    case control(socketPath: String)

    /// Whether this check probes an external endpoint (an HTTP URL or a control
    /// socket) rather than mere process liveness. Only an endpoint check can tell
    /// that a service is already being served by something the supervisor did not
    /// launch, which is what makes adopting an externally-managed instance safe
    /// (issue #380). A `.liveness` service has no such surface, so it is never
    /// adopted, only launched.
    public var isEndpointCheck: Bool {
        switch self {
        case .liveness: false
        case .http, .control: true
        }
    }
}

/// Checks whether a service's readiness check currently passes.
///
/// Injecting this keeps the supervisor's readiness and monitoring logic testable
/// without real network calls or a live control socket.
public protocol HealthProbe: Sendable {
    /// Whether the service behind `check` currently reports ready.
    ///
    /// - Parameter check: The readiness check to run.
    /// - Returns: `true` when the check passes, `false` on any failure or error.
    func isHealthy(_ check: ReadinessCheck) async -> Bool
}

/// Reads a sidecar's endpoint health over its local control socket.
///
/// Split out from the probe so the socket dance (connect, `hello`, `status`) can be
/// faked in tests, and so the probe itself stays a pure router between check kinds.
public protocol SidecarStatusReading: Sendable {
    /// Whether the sidecar listening on `socketPath` has a bound iroh endpoint.
    ///
    /// - Parameter socketPath: The control socket to dial.
    /// - Returns: `true` only on a `status` reply with `bound: true`.
    func isBound(socketPath: String) async -> Bool
}

/// The production status reader: one short-lived control-socket session per probe.
///
/// A fresh connection per tick rather than a held one, because a held session would
/// have to be torn down and rebuilt across every sidecar restart, which is exactly the
/// event the probe exists to notice. The socket is local and the handshake is two
/// lines, so the cost is negligible next to the correctness.
public struct SidecarControlStatus: SidecarStatusReading {
    private let clientVersion: String
    private let timeout: TimeInterval

    /// Creates a status reader.
    ///
    /// - Parameters:
    ///   - clientVersion: The version reported in the `hello` handshake. Defaults to the
    ///     app's marketing version, or `0.0.0-dev` outside a bundle.
    ///   - timeout: How long to wait for the whole exchange before calling the sidecar
    ///     unhealthy, in seconds. Defaults to 2, matching the HTTP branch.
    public init(clientVersion: String? = nil, timeout: TimeInterval = 2) {
        self.clientVersion = clientVersion
            ?? (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.0.0-dev")
        self.timeout = timeout
    }

    public func isBound(socketPath: String) async -> Bool {
        // Raced against a deadline rather than simply awaited. A sidecar can accept the
        // connection (the kernel backlog does that for it) and then never reply, and the
        // control channel's read is a blocking `read(2)` on its own queue with no timeout
        // and no cancellation. An un-deadlined await here would hang `checkHealth()`
        // forever: nothing in the fleet would ever be probed or restarted again, and the
        // dashboard would freeze on a stale snapshot.
        //
        // The exchange runs as an UNSTRUCTURED task on purpose. A task group would be the
        // obvious way to race two things, but a group awaits every child before it
        // returns, so a wedged read would keep the group (and this call) alive exactly as
        // long as the naive version. Abandoning the task instead leaks its thread and its
        // descriptor until the socket closes, which is the lesser evil by a wide margin.
        let clientVersion = clientVersion
        let exchange = Task { await Self.readStatus(socketPath: socketPath, clientVersion: clientVersion) }
        let deadline = UInt64(max(0, timeout) * 1_000_000_000)
        return await withCheckedContinuation { continuation in
            let gate = FirstResult(continuation: continuation)
            Task {
                let bound = await exchange.value
                gate.settle(bound)
            }
            Task {
                try? await Task.sleep(nanoseconds: deadline)
                gate.settle(false)
                exchange.cancel()
            }
        }
    }

    /// The exchange itself: connect, greet, ask for `status`.
    private static func readStatus(socketPath: String, clientVersion: String) async -> Bool {
        do {
            let session = try await SidecarClient(socketPath: socketPath).connect()
            _ = try await session.hello(client: "mac-app", clientVersion: clientVersion)
            return try await session.status().bound
        } catch {
            return false
        }
    }
}

/// A one-shot gate: the first of several racing tasks to report wins, the rest are
/// dropped. A lock rather than an actor because resuming a continuation exactly once is a
/// correctness requirement, not a scheduling preference: an actor hop would let two
/// callers both observe "not settled yet" and resume the same continuation twice, which
/// traps.
private final class FirstResult: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Bool, Never>?

    init(continuation: CheckedContinuation<Bool, Never>) {
        self.continuation = continuation
    }

    /// Resumes the awaiting caller with `value`, if nothing has resumed it yet.
    func settle(_ value: Bool) {
        lock.lock()
        let pending = continuation
        continuation = nil
        lock.unlock()
        pending?.resume(returning: value)
    }
}

/// The production probe: it routes each check kind to the way that check is answered.
///
/// HTTP checks are a short-timeout GET treating a 2xx status as ready; control checks
/// go to the sidecar status reader; a liveness check is ready by definition (the caller
/// only asks once it knows the process is alive).
public struct ServiceHealthProbe: HealthProbe {
    private let timeout: TimeInterval
    private let session: URLSession
    private let sidecarStatus: SidecarStatusReading

    /// Creates a probe.
    ///
    /// - Parameters:
    ///   - timeout: Per-request timeout in seconds for HTTP checks. Defaults to 2.
    ///   - session: The URL session HTTP checks use. Defaults to the shared session.
    ///   - sidecarStatus: How control-socket checks are answered. Defaults to a real
    ///     control-socket reader.
    public init(
        timeout: TimeInterval = 2,
        session: URLSession = .shared,
        sidecarStatus: SidecarStatusReading = SidecarControlStatus()
    ) {
        self.timeout = timeout
        self.session = session
        self.sidecarStatus = sidecarStatus
    }

    public func isHealthy(_ check: ReadinessCheck) async -> Bool {
        switch check {
        case .liveness:
            true
        case let .http(url):
            await isHTTPHealthy(url)
        case let .control(socketPath):
            await sidecarStatus.isBound(socketPath: socketPath)
        }
    }

    private func isHTTPHealthy(_ url: URL) async -> Bool {
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = timeout
        do {
            let (_, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                return false
            }
            return (200 ..< 300).contains(http.statusCode)
        } catch {
            return false
        }
    }
}
