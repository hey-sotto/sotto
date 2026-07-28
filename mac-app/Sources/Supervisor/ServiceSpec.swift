// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import TransportClient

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
                    // The orchestrator reaches the sidecar over the same local control
                    // socket the sidecar listens on (config-and-secrets.md section 4.6).
                    "SOTTO_SIDECAR_SOCKET": SidecarConstants.defaultSocketPath,
                ]
            )
        case .sidecar:
            // The `listen` subcommand requires SOTTO_SIDECAR_SOCKET and
            // SOTTO_SIDECAR_STATE_DIR (no CLI defaults), so both are supplied here or the
            // process would exit immediately. The socket is the canonical path the
            // mac-app dials (SidecarConstants), and the state dir is a sibling directory;
            // the sidecar creates both parents on first run.
            ServiceSpec(
                service: .sidecar,
                executable: "sotto-sidecar",
                arguments: ["listen"],
                environment: [
                    "SOTTO_SIDECAR_SOCKET": SidecarConstants.defaultSocketPath,
                    "SOTTO_SIDECAR_STATE_DIR": sidecarStateDirectory,
                ]
            )
        }
    }

    /// The sidecar's state directory: `~/Library/Application Support/SOTTO/sidecar`.
    ///
    /// A sibling of the control socket. The sidecar's secret key and trust store default
    /// to `node.key` and `trust.json` within it, and the sidecar creates the directory on
    /// first run.
    private static var sidecarStateDirectory: String {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/SOTTO/sidecar", isDirectory: true)
            .path
    }

    /// The default fleet the supervisor manages: the required services only, in menu
    /// order.
    ///
    /// A distributed appliance launches the orchestrator, the transport sidecar, and
    /// Ollama and nothing else. On-device STT/TTS is canonical (#242), so the Mac speech
    /// services are opt-in (`optionalDefaults`) and their absence is never an unhealthy
    /// state: they are simply not in this fleet.
    static var defaults: [ServiceSpec] {
        ManagedService.requiredServices.map { ServiceSpec.default(for: $0) }
    }

    /// Specs for the opt-in Mac speech services (Parakeet, Kokoro), in menu order.
    ///
    /// These back only the optional, unused Mac fused `/v1/voice/turn` fallback. An
    /// operator can add them to a supervisor to run them, but they are never in the
    /// default fleet.
    static var optionalDefaults: [ServiceSpec] {
        ManagedService.optionalServices.map { ServiceSpec.default(for: $0) }
    }

    /// Default specs for every managed service (required plus optional), in menu order.
    static var all: [ServiceSpec] {
        ManagedService.allCases.map { ServiceSpec.default(for: $0) }
    }
}
