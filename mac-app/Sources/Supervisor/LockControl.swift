// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Whether the orchestrator's store is currently locked (issue #312).
///
/// A panic lock drops the in-RAM session key and closes the store engines, so every
/// turn is refused with a 503 until the store is unlocked again. `unknown` is the
/// honest answer when the orchestrator cannot be reached at all (stopped, or the
/// control plane never responded), distinct from a confirmed unlocked store.
public enum LockState: Sendable, Equatable {
    case unlocked
    case locked
    case unknown
}

/// A failure from the orchestrator lock control plane.
public enum LockControlError: Error, Equatable {
    /// The orchestrator answered with a non-success status. `code` is the OpenAI-style
    /// error code from the envelope when one was present (for example `invalid_key`).
    case http(status: Int, code: String?)
    /// The request never reached the orchestrator (it is stopped, or the socket failed).
    case transport
}

/// The orchestrator's panic/lock control plane, as the mac-app supervisor drives it.
///
/// Injecting this keeps `LockController` testable without a live orchestrator: a fake
/// records the calls and chooses the outcome. The trigger is supervisor-owned (a local
/// loopback control-plane call with no iroh peer identity), so the orchestrator exempts
/// these paths from its peer-header backstop (issue #312).
public protocol LockControl: Sendable {
    /// Panic-lock the store: drop the in-RAM key, bump the sync epoch, close the engines.
    func lock() async throws
    /// Lift a panic lock, holding the session key again when encryption is on.
    ///
    /// - Parameter key: The base64 session key from the paired phone, or `nil` when
    ///   field-level encryption is off (unlocking then only clears the lock).
    func unlock(key: String?) async throws
    /// The store's current lock state, read from the readiness probe.
    func readiness() async -> LockState
}

/// The production control plane: loopback HTTP against the orchestrator on the Mac.
///
/// `/v1/lock` and `/v1/unlock` are the supervisor-owned control endpoints; `/health/ready`
/// reports the lock. Matching the `HTTPHealthProbe` pattern, this thin client is not itself
/// unit-tested over the network; the load-bearing status-to-state mapping is factored into
/// the pure `lockState(status:body:)` and tested directly.
public struct HTTPLockControl: LockControl {
    /// The orchestrator base URL (native posture: loopback on port 8000).
    public let baseURL: URL
    private let timeout: TimeInterval

    /// Creates an HTTP lock control client.
    ///
    /// - Parameters:
    ///   - baseURL: The orchestrator base URL. Defaults to `http://127.0.0.1:8000`.
    ///   - timeout: Per-request timeout in seconds. Defaults to 5.
    public init(
        baseURL: URL = URL(string: "http://127.0.0.1:8000")!,
        timeout: TimeInterval = 5
    ) {
        self.baseURL = baseURL
        self.timeout = timeout
    }

    public func lock() async throws {
        try await post(path: "/v1/lock", body: nil)
    }

    public func unlock(key: String?) async throws {
        // An omitted key is a valid unlock (encryption off), and the orchestrator's
        // UnlockRequest defaults `key` to null, so send an empty object rather than a
        // JSON null (which JSONSerialization cannot encode as a bare value here).
        let payload: [String: String] = key.map { ["key": $0] } ?? [:]
        let body = try JSONSerialization.data(withJSONObject: payload)
        try await post(path: "/v1/unlock", body: body)
    }

    public func readiness() async -> LockState {
        var request = URLRequest(url: baseURL.appendingPathComponent("/health/ready"))
        request.httpMethod = "GET"
        request.timeoutInterval = timeout
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                return .unknown
            }
            return Self.lockState(status: http.statusCode, body: data)
        } catch {
            return .unknown
        }
    }

    /// POSTs a control request, mapping a non-2xx status onto a `LockControlError`.
    private func post(path: String, body: Data?) async throws {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.httpMethod = "POST"
        request.timeoutInterval = timeout
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await URLSession.shared.data(for: request)
        } catch {
            throw LockControlError.transport
        }
        guard let http = response as? HTTPURLResponse else {
            throw LockControlError.transport
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            throw LockControlError.http(status: http.statusCode, code: Self.errorCode(from: data))
        }
    }

    /// Maps a `/health/ready` HTTP status and body onto a `LockState`.
    ///
    /// A 200 is a serving, unlocked store. A 503 whose error code is `orchestrator_locked`
    /// is a locked store. Any other reachable response (a backend-down 503) is unlocked but
    /// degraded, which is not a lock. An unparseable body is `unknown` rather than a guess.
    ///
    /// - Parameters:
    ///   - status: The HTTP status code.
    ///   - body: The response body (an OpenAI-style error envelope on a 503).
    /// - Returns: The lock state the status and body imply.
    static func lockState(status: Int, body: Data) -> LockState {
        if (200 ..< 300).contains(status) {
            return .unlocked
        }
        switch errorCode(from: body) {
        case "orchestrator_locked":
            return .locked
        case .some:
            return .unlocked
        case .none:
            return .unknown
        }
    }

    /// Extracts `error.code` from an OpenAI-style error envelope, or `nil` when absent.
    ///
    /// - Parameter body: The response body.
    /// - Returns: The error code string, or `nil` when the body is not such an envelope.
    static func errorCode(from body: Data) -> String? {
        guard
            let object = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
            let error = object["error"] as? [String: Any],
            let code = error["code"] as? String
        else {
            return nil
        }
        return code
    }
}
