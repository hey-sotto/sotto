// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// How a single native service is launched and checked for readiness.
///
/// A spec is the supervisor's contract with one service: the executable to run, its
/// arguments and environment, and an optional HTTP readiness probe. A service with no
/// probe is considered ready as soon as its process is alive (liveness only), which is
/// the right model for the sidecar (a Unix socket, no HTTP surface) and for services
/// whose health endpoints are not yet contract-defined.
public struct ServiceSpec: Sendable, Equatable {
    /// The service this spec launches.
    public let service: ManagedService
    /// The executable to run: a bare name resolved in a fixed set of trusted
    /// directories (never `PATH`), or an absolute path.
    public let executable: String
    /// Command-line arguments passed to the executable.
    public let arguments: [String]
    /// Environment overrides layered onto the inherited process environment.
    public let environment: [String: String]
    /// An HTTP endpoint that returns a success status once the service is ready, or
    /// `nil` for liveness-only supervision.
    public let healthURL: URL?

    /// Creates a service spec.
    ///
    /// - Parameters:
    ///   - service: The service this spec launches.
    ///   - executable: The executable to run (name resolved in a trusted directory or
    ///     an absolute path).
    ///   - arguments: Command-line arguments. Defaults to none.
    ///   - environment: Environment overrides layered onto the inherited environment.
    ///     Defaults to none.
    ///   - healthURL: An HTTP readiness endpoint, or `nil` for liveness-only.
    public init(
        service: ManagedService,
        executable: String,
        arguments: [String] = [],
        environment: [String: String] = [:],
        healthURL: URL? = nil
    ) {
        self.service = service
        self.executable = executable
        self.arguments = arguments
        self.environment = environment
        self.healthURL = healthURL
    }
}

public extension ServiceSpec {
    /// The default spec for a service in the native macOS posture.
    ///
    /// Ports and hosts follow `docs/specs/config-and-secrets.md` (the native column):
    /// Ollama on `127.0.0.1:11434`, the orchestrator on `127.0.0.1:8000`, Kokoro on
    /// `127.0.0.1:8880`. Only Ollama has a well-known HTTP readiness endpoint
    /// (`/api/version`); the others are supervised for liveness until their health
    /// contracts are defined (the orchestrator rejects loopback requests without an
    /// `X-Sotto-Peer` header, and Kokoro exposes only a POST speech endpoint).
    ///
    /// Executable names are the bundled helpers the mac-app ships; the runner resolves
    /// each to an absolute path inside a fixed set of trusted directories (the app
    /// bundle first), never against `PATH`.
    ///
    /// - Parameter service: The service to build a default spec for.
    /// - Returns: A ready-to-launch `ServiceSpec`.
    static func `default`(for service: ManagedService) -> ServiceSpec {
        switch service {
        case .ollama:
            ServiceSpec(
                service: .ollama,
                executable: "ollama",
                arguments: ["serve"],
                environment: ["OLLAMA_HOST": "127.0.0.1:11434"],
                healthURL: URL(string: "http://127.0.0.1:11434/api/version")
            )
        case .parakeet:
            ServiceSpec(
                service: .parakeet,
                executable: "sotto-parakeet"
            )
        case .kokoro:
            ServiceSpec(
                service: .kokoro,
                executable: "sotto-kokoro"
            )
        case .orchestrator:
            ServiceSpec(
                service: .orchestrator,
                executable: "sotto-orchestrator",
                environment: [
                    "SOTTO_ORCH_HOST": "127.0.0.1",
                    "SOTTO_ORCH_PORT": "8000",
                    "OLLAMA_HOST": "http://127.0.0.1:11434",
                    "SOTTO_TTS_HOST": "http://127.0.0.1:8880",
                ]
            )
        case .sidecar:
            ServiceSpec(
                service: .sidecar,
                executable: "sotto-sidecar",
                arguments: ["listen"]
            )
        }
    }

    /// Default specs for every managed service, in menu order.
    static var defaults: [ServiceSpec] {
        ManagedService.allCases.map { ServiceSpec.default(for: $0) }
    }
}
