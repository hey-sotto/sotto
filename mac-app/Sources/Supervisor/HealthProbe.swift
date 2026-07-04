// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Checks whether a service's HTTP readiness endpoint reports healthy.
///
/// Injecting this keeps the supervisor's readiness and monitoring logic testable
/// without real network calls.
public protocol HealthProbe: Sendable {
    /// Whether the endpoint at `url` currently reports healthy.
    ///
    /// - Parameter url: The readiness endpoint to probe.
    /// - Returns: `true` on a success status, `false` on any failure or error.
    func isHealthy(_ url: URL) async -> Bool
}

/// The production probe: a short-timeout HTTP GET treating a 2xx status as healthy.
public struct HTTPHealthProbe: HealthProbe {
    private let timeout: TimeInterval

    /// Creates an HTTP health probe.
    ///
    /// - Parameter timeout: Per-request timeout in seconds. Defaults to 2.
    public init(timeout: TimeInterval = 2) {
        self.timeout = timeout
    }

    public func isHealthy(_ url: URL) async -> Bool {
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = timeout
        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                return false
            }
            return (200 ..< 300).contains(http.statusCode)
        } catch {
            return false
        }
    }
}
