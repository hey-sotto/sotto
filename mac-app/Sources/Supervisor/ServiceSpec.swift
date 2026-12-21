// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import TransportClient

/// How a single native service is launched and checked for readiness.
///
/// A spec is the supervisor's contract with one service: the executable to run, its
/// arguments and environment, and the readiness check that says it can actually serve.
/// Every service in the default fleet carries a real check; `.liveness` (ready as soon
/// as the process is alive) remains available for an operator-defined spec with no
/// readiness surface at all.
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
    /// How readiness is decided for this service.
    public let readiness: ReadinessCheck
    /// How long after launch the service has to pass its readiness check before the
    /// supervisor gives up on it, in seconds.
    public let readinessTimeout: TimeInterval
    /// Whether the supervisor should adopt an already-running external instance of
    /// this service instead of launching its own. True only for services that are
    /// legitimately managed elsewhere (ollama, which may run under Homebrew or an
    /// observability-proxy stack); the services the app bundles and owns
    /// (orchestrator, sidecar) leave this false so a stale duplicate is the app's
    /// own agent to restart, not an external instance to defer to (issue #380).
    public let adoptExternal: Bool

    /// Creates a service spec.
    ///
    /// - Parameters:
    ///   - service: The service this spec launches.
    ///   - executable: The executable to run (name resolved in a trusted directory or
    ///     an absolute path).
    ///   - arguments: Command-line arguments. Defaults to none.
    ///   - environment: Environment overrides layered onto the inherited environment.
    ///     Defaults to none.
    ///   - readiness: How readiness is decided. Defaults to `.liveness`.
    ///   - readinessTimeout: Seconds after launch to keep polling before giving up.
    ///     Defaults to 5.
    ///   - adoptExternal: Whether to adopt an already-running external instance rather
    ///     than launch one. Defaults to false.
    public init(
        service: ManagedService,
        executable: String,
        arguments: [String] = [],
        environment: [String: String] = [:],
        readiness: ReadinessCheck = .liveness,
        readinessTimeout: TimeInterval = 5,
        adoptExternal: Bool = false
    ) {
        self.service = service
        self.executable = executable
        self.arguments = arguments
        self.environment = environment
        self.readiness = readiness
        self.readinessTimeout = readinessTimeout
        self.adoptExternal = adoptExternal
    }
}

public extension ServiceSpec {
    /// The default spec for a service in the native macOS posture.
    ///
    /// Ports and hosts follow `docs/specs/config-and-secrets.md` (the native column):
    /// Ollama on `127.0.0.1:11434`, the orchestrator on `127.0.0.1:8000`, the recognizer on
    /// `127.0.0.1:8001`, Kokoro on `127.0.0.1:8880`. Each carries a real readiness check
    /// rather than bare liveness:
    ///
    /// - Ollama answers `GET /api/version`.
    /// - The orchestrator answers `GET /health`, which is peer-exempt (api.md sections 3
    ///   and 4) so a loopback probe with no `X-Sotto-Peer` header is served. Deliberately
    ///   not `/health/ready`: that one calls the model backend, so a down Ollama would
    ///   make the orchestrator read unhealthy and the supervisor would restart the wrong
    ///   service, repeatedly.
    /// - The recognizer and Kokoro answer `GET /health` (server/stt/README.md,
    ///   docs/specs/testing.md section on the packaged golden path).
    /// - The sidecar has no HTTP surface, so its check is the control-socket `status`
    ///   call (transport.md section 2.6), which reports whether the iroh endpoint bound.
    ///
    /// The readiness windows differ per service because their cold starts do. The
    /// orchestrator loads the active model in the background, so `/health` does not wait
    /// for a cold model load, but importing it (store migrations, the memory stack) still
    /// takes real time on a cold boot, and the speech services load their own models;
    /// giving them a real check on a five-second window would have the supervisor kill a
    /// perfectly healthy service mid-start. The container stack allows
    /// the same orchestrator probe 20 s of grace plus 5 retries at 10 s
    /// (`server/docker-compose.yml`), so these are the same order of patience.
    ///
    /// Executable names are the bundled helpers the mac-app ships; the runner resolves
    /// each to an absolute path inside a fixed set of trusted directories (the app
    /// bundle first), never against `PATH`.
    ///
    /// - Parameter service: The service to build a default spec for.
    /// - Returns: A ready-to-launch `ServiceSpec`.
    static func `default`(for service: ManagedService) -> ServiceSpec {
        `default`(for: service, configuration: .defaults)
    }

    /// The spec for a service under an operator-edited configuration.
    ///
    /// Same posture as `default(for:)`, with the ports and relay the
    /// mac-app's Settings surface owns folded in. Building with
    /// `ServiceConfiguration.defaults` is identical to the unconfigured spec.
    ///
    /// - Parameters:
    ///   - service: The service to build a spec for.
    ///   - configuration: The operator-edited knobs.
    ///   - bundle: The app bundle the orchestrator's evaluation data ships in. Defaults
    ///     to the running app.
    /// - Returns: A ready-to-launch `ServiceSpec`.
    static func `default`(
        for service: ManagedService,
        configuration: ServiceConfiguration,
        bundle: Bundle = .main
    ) -> ServiceSpec {
        switch service {
        case .ollama: ollama(configuration)
        case .recognizer: recognizer
        case .kokoro: kokoro
        case .orchestrator: orchestrator(configuration, bundle: bundle)
        case .sidecar: sidecar(configuration)
        }
    }

    /// The `Contents/Resources` subdirectory `package.sh` stages the orchestrator's
    /// evaluation data into, laid out the way `SOTTO_EVAL_DATA_DIR` expects
    /// (`comparison/<suite>/comparison.json`).
    static let evalDataDirectoryName = "EvalData"

    /// The evaluation data the bundle carries, if any.
    ///
    /// A packaged orchestrator is not a source checkout, so it cannot find the
    /// comparison beside its own code: without this directory it has no recommended
    /// model, every model reads "Not evaluated", and a local evaluation gets no verdict.
    /// A development build run outside a bundle has none, and the orchestrator then
    /// falls back to its source tree.
    ///
    /// - Parameter bundle: The app bundle to look in.
    /// - Returns: The bundled directory, or nil when the bundle has none.
    static func bundledEvalDataDirectory(in bundle: Bundle) -> URL? {
        guard let resources = bundle.resourceURL else { return nil }
        let directory = resources.appendingPathComponent(evalDataDirectoryName, isDirectory: true)
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: directory.path, isDirectory: &isDirectory),
              isDirectory.boolValue
        else { return nil }
        return directory
    }

    /// The model engine on Metal, ready once it answers `GET /api/version`.
    private static func ollama(_ configuration: ServiceConfiguration) -> ServiceSpec {
        ServiceSpec(
            service: .ollama,
            executable: "ollama",
            arguments: ["serve"],
            // OLLAMA_KEEP_ALIVE=-1 keeps a loaded model resident instead of unloading it
            // after Ollama's 5-minute idle default, so a turn after a quiet spell does not
            // cold-load a 26-31B model. This matters only when sotto manages Ollama; an
            // adopted external instance (adoptExternal) keeps its own config. Mirrors the
            // deploy/mac-mini launchd agent.
            environment: [
                "OLLAMA_HOST": configuration.ollamaAuthority,
                "OLLAMA_KEEP_ALIVE": "-1",
            ],
            readiness: .http(URL(string: "http://\(configuration.ollamaAuthority)/api/version")!),
            readinessTimeout: 30,
            // Ollama is often already running under its own agent (Homebrew, an
            // observability-proxy stack), so by default adopt a healthy external instance
            // rather than spawning a duplicate that clashes on the port (#380). When the
            // operator opts into sotto managing the model engine, stop adopting and own the
            // agent (so its version and env are sotto's); that requires no competing
            // external Ollama on the port.
            adoptExternal: !configuration.manageModelEngine
        )
    }

    /// The Mac recognizer, ready once `GET /health` answers (it is 503 until the model loads).
    ///
    /// Loopback only: the service has no bind-host setting. The model folder is the only
    /// configuration the app passes, so no model name is written here.
    private static var recognizer: ServiceSpec {
        ServiceSpec(
            service: .recognizer,
            executable: "sotto-recognizer",
            environment: [
                "SOTTO_RECOGNIZER_MODEL_DIR": RecognizerModel.installDirectory.path,
                "SOTTO_RECOGNIZER_PORT": "8001",
            ],
            readiness: .http(URL(string: "http://127.0.0.1:8001/health")!),
            readinessTimeout: 180
        )
    }

    /// Kokoro-FastAPI, ready once it answers `GET /health`.
    private static var kokoro: ServiceSpec {
        ServiceSpec(
            service: .kokoro,
            executable: "sotto-kokoro",
            readiness: .http(URL(string: "http://127.0.0.1:8880/health")!),
            readinessTimeout: 180
        )
    }

    /// The orchestrator, ready once it answers the peer-exempt `GET /health`.
    ///
    /// No `SOTTO_MODEL*` variable is exported: the model is chosen in the Models pane and
    /// the orchestrator reads it from its own prefs. `SOTTO_EVAL_DATA_DIR` points at the
    /// evaluation data inside the app bundle when the bundle carries it, so a packaged
    /// orchestrator has the recommended model and the per-model verdicts.
    private static func orchestrator(_ configuration: ServiceConfiguration, bundle: Bundle) -> ServiceSpec {
        // The orchestrator's model target: an explicit override (an observability proxy
        // that forwards to Ollama) when set, else native Ollama directly.
        let ollamaHost = configuration.ollamaHostOverride.isEmpty
            ? "http://\(configuration.ollamaAuthority)"
            : configuration.ollamaHostOverride
        var environment = [
            "SOTTO_ORCH_HOST": "127.0.0.1",
            "SOTTO_ORCH_PORT": String(configuration.orchestratorPort),
            "OLLAMA_HOST": ollamaHost,
            "SOTTO_TTS_HOST": "http://127.0.0.1:8880",
            // The orchestrator reaches the sidecar over the same local control
            // socket the sidecar listens on (config-and-secrets.md section 4.6).
            "SOTTO_SIDECAR_SOCKET": SidecarConstants.defaultSocketPath,
        ]
        if !configuration.ollamaApiKey.isEmpty {
            environment["SOTTO_OLLAMA_API_KEY"] = configuration.ollamaApiKey
        }
        // The orchestrator makes no tool callable unless the deployment opts in, and
        // web_search additionally needs a SearXNG instance to call.
        if configuration.toolsEnabled {
            environment["SOTTO_TOOLS_ENABLED"] = "1"
        }
        if !configuration.searxngURL.isEmpty {
            environment["SOTTO_SEARXNG_URL"] = configuration.searxngURL
        }
        if let evalData = bundledEvalDataDirectory(in: bundle) {
            environment["SOTTO_EVAL_DATA_DIR"] = evalData.path
        }
        return ServiceSpec(
            service: .orchestrator,
            executable: "sotto-orchestrator",
            environment: environment,
            readiness: .http(URL(string: "http://127.0.0.1:\(configuration.orchestratorPort)/health")!),
            readinessTimeout: 120
        )
    }

    /// The transport sidecar in listen mode, ready once `status` reports a bound endpoint.
    ///
    /// The `listen` subcommand requires SOTTO_SIDECAR_SOCKET and SOTTO_SIDECAR_STATE_DIR
    /// (no CLI defaults), so both are supplied here or the process would exit immediately.
    /// The socket is the canonical path the mac-app dials (SidecarConstants), and the
    /// state dir is a sibling directory; the sidecar creates both parents on first run.
    ///
    /// The relay and the bind port are exported only when the operator set them: an
    /// empty relay is the default community relays and port 0 is ephemeral, which is
    /// exactly what the sidecar does with the variables absent.
    private static func sidecar(_ configuration: ServiceConfiguration) -> ServiceSpec {
        var environment = [
            "SOTTO_SIDECAR_SOCKET": SidecarConstants.defaultSocketPath,
            "SOTTO_SIDECAR_STATE_DIR": sidecarStateDirectory,
            // Where an accepted peer tunnel is bridged to. It has to track the
            // orchestrator's port: a stale backend forwards the phone's traffic to a
            // closed port while every local health check still reads green.
            "SOTTO_SIDECAR_BACKEND": configuration.orchestratorAuthority,
        ]
        if !configuration.relayURL.isEmpty {
            environment["SOTTO_IROH_RELAY_URL"] = configuration.relayURL
        }
        if configuration.irohBindPort != 0 {
            environment["SOTTO_IROH_BIND_PORT"] = String(configuration.irohBindPort)
        }
        return ServiceSpec(
            service: .sidecar,
            executable: "sotto-sidecar",
            arguments: ["listen"],
            environment: environment,
            readiness: .control(socketPath: SidecarConstants.defaultSocketPath),
            readinessTimeout: 30
        )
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
        defaults(configuration: .defaults)
    }

    /// The default fleet under an operator-edited configuration, in menu order.
    ///
    /// - Parameter configuration: The operator-edited ports and relay.
    /// - Returns: One spec per required service.
    static func defaults(configuration: ServiceConfiguration) -> [ServiceSpec] {
        defaults(configuration: configuration, macTranscription: false)
    }

    /// The default fleet, plus the Mac recognizer when the owner has turned Mac transcription on.
    ///
    /// - Parameters:
    ///   - configuration: The operator-edited ports and relay.
    ///   - macTranscription: Whether the opt-in recognizer joins the fleet (last in menu order).
    /// - Returns: One spec per required service, then the recognizer if on.
    static func defaults(configuration: ServiceConfiguration, macTranscription: Bool) -> [ServiceSpec] {
        let required = ManagedService.requiredServices.map {
            ServiceSpec.default(for: $0, configuration: configuration)
        }
        return macTranscription ? required + [ServiceSpec.default(for: .recognizer)] : required
    }

    /// Specs for the opt-in Mac speech services (the recognizer, Kokoro), in menu order.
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
