// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import TransportClient
import XCTest

/// Tests for the operator-configurable half of the fleet's launch specs.
///
/// The mac-app's Settings surface writes ports, model tags, and the relay; those reach
/// the services only as spec environment and readiness URLs, so this is where the
/// mapping is pinned. Only knobs with a documented contract in
/// `docs/specs/config-and-secrets.md` section 4 are configurable: an unset (empty)
/// model tag or relay URL must leave the variable out entirely so the service keeps
/// its own default rather than being pinned to a guess.
final class ServiceConfigurationTests: XCTestCase {
    func testDefaultConfigurationMatchesTheNativePosture() {
        // The defaults are the native column of config-and-secrets.md section 11.
        let configuration = ServiceConfiguration.defaults
        XCTAssertEqual(configuration.orchestratorPort, 8000)
        XCTAssertEqual(configuration.ollamaPort, 11434)
        XCTAssertEqual(configuration.irohBindPort, 0)
        XCTAssertEqual(configuration.relayURL, "")
        XCTAssertEqual(configuration.fastModel, "")
        XCTAssertEqual(configuration.qualityModel, "")
    }

    func testDefaultConfigurationRebuildsTodaysSpecs() {
        // The configured path is the only path: building with the defaults has to be
        // byte-identical to the unconfigured fleet, or the appliance changes behavior
        // the first time somebody opens Settings and saves nothing.
        XCTAssertEqual(ServiceSpec.defaults(configuration: .defaults), ServiceSpec.defaults)
        for service in ManagedService.allCases {
            XCTAssertEqual(
                ServiceSpec.default(for: service, configuration: .defaults),
                ServiceSpec.default(for: service)
            )
        }
    }

    func testOrchestratorPortReachesTheEnvironmentAndTheReadinessCheck() throws {
        var configuration = ServiceConfiguration.defaults
        configuration.orchestratorPort = 8123
        let spec = ServiceSpec.default(for: .orchestrator, configuration: configuration)

        XCTAssertEqual(spec.environment["SOTTO_ORCH_PORT"], "8123")
        XCTAssertEqual(spec.readiness, try .http(XCTUnwrap(URL(string: "http://127.0.0.1:8123/health"))))
        // The host is not configurable: a native run never binds anything but loopback.
        XCTAssertEqual(spec.environment["SOTTO_ORCH_HOST"], "127.0.0.1")
    }

    func testOllamaPortReachesBothTheEngineAndTheOrchestratorThatDialsIt() throws {
        var configuration = ServiceConfiguration.defaults
        configuration.ollamaPort = 11500
        let ollama = ServiceSpec.default(for: .ollama, configuration: configuration)
        let orchestrator = ServiceSpec.default(for: .orchestrator, configuration: configuration)

        XCTAssertEqual(ollama.environment["OLLAMA_HOST"], "127.0.0.1:11500")
        // Managed Ollama keeps a loaded model resident so a turn after idle is not a cold load.
        XCTAssertEqual(ollama.environment["OLLAMA_KEEP_ALIVE"], "-1")
        XCTAssertEqual(ollama.readiness, try .http(XCTUnwrap(URL(string: "http://127.0.0.1:11500/api/version"))))
        // Moving the engine without moving the client that dials it would leave the
        // orchestrator talking to a closed port.
        XCTAssertEqual(orchestrator.environment["OLLAMA_HOST"], "http://127.0.0.1:11500")
    }

    func testManageModelEngineControlsWhetherOllamaIsAdopted() {
        // Default: adopt a healthy external Ollama rather than clashing on the port (#380).
        let adopted = ServiceSpec.default(for: .ollama, configuration: .defaults)
        XCTAssertTrue(adopted.adoptExternal)

        // Opt in: Sotto owns the agent, so it never defers to an external instance.
        var managed = ServiceConfiguration.defaults
        managed.manageModelEngine = true
        XCTAssertFalse(ServiceSpec.default(for: .ollama, configuration: managed).adoptExternal)
    }

    func testModelTagsAreExportedOnlyWhenSet() {
        var configuration = ServiceConfiguration.defaults
        configuration.fastModel = "gemma4:26b"
        configuration.qualityModel = "gemma4:31b-it-qat"
        let pinned = ServiceSpec.default(for: .orchestrator, configuration: configuration)

        XCTAssertEqual(pinned.environment["SOTTO_MODEL_FAST"], "gemma4:26b")
        XCTAssertEqual(pinned.environment["SOTTO_MODEL_QUALITY"], "gemma4:31b-it-qat")

        // Empty means "leave it to the orchestrator's own config", not "pin the empty
        // string": exporting a blank tag would fail startup on a deployment that sets
        // the real (`-mlx`) tags in its own environment.
        let unpinned = ServiceSpec.default(for: .orchestrator, configuration: .defaults)
        XCTAssertNil(unpinned.environment["SOTTO_MODEL_FAST"])
        XCTAssertNil(unpinned.environment["SOTTO_MODEL_QUALITY"])
    }

    func testRelayAndBindPortReachTheSidecarOnlyWhenSet() {
        var configuration = ServiceConfiguration.defaults
        configuration.relayURL = "https://relay.example.com"
        configuration.irohBindPort = 41641
        let configured = ServiceSpec.default(for: .sidecar, configuration: configuration)

        XCTAssertEqual(configured.environment["SOTTO_IROH_RELAY_URL"], "https://relay.example.com")
        XCTAssertEqual(configured.environment["SOTTO_IROH_BIND_PORT"], "41641")
        // The socket and state dir stay where every local client already looks.
        XCTAssertEqual(configured.environment["SOTTO_SIDECAR_SOCKET"], SidecarConstants.defaultSocketPath)

        // Empty relay means the default n0 community relays, and port 0 means ephemeral,
        // which is what the sidecar already does with the variables absent.
        let plain = ServiceSpec.default(for: .sidecar, configuration: .defaults)
        XCTAssertNil(plain.environment["SOTTO_IROH_RELAY_URL"])
        XCTAssertNil(plain.environment["SOTTO_IROH_BIND_PORT"])
    }

    func testTheSidecarBridgesToTheOrchestratorsActualPort() {
        // The sidecar forwards every trusted peer stream to SOTTO_SIDECAR_BACKEND
        // (config-and-secrets.md section 4.6). Moving the orchestrator without moving
        // this forwards the phone's traffic to a closed port, while the orchestrator's
        // own health check keeps reading green on the new one: the link dies silently.
        var configuration = ServiceConfiguration.defaults
        configuration.orchestratorPort = 8123
        let moved = ServiceSpec.default(for: .sidecar, configuration: configuration)
        XCTAssertEqual(moved.environment["SOTTO_SIDECAR_BACKEND"], "127.0.0.1:8123")

        let plain = ServiceSpec.default(for: .sidecar, configuration: .defaults)
        XCTAssertEqual(plain.environment["SOTTO_SIDECAR_BACKEND"], "127.0.0.1:8000")
    }

    func testConfiguredDefaultsStayTheRequiredFleet() {
        // Configuring ports must not quietly enlist the optional speech services.
        var configuration = ServiceConfiguration.defaults
        configuration.orchestratorPort = 8123
        let covered = ServiceSpec.defaults(configuration: configuration).map(\.service)
        XCTAssertEqual(covered, ManagedService.requiredServices)
    }

    func testSupervisorReconfigureAppliesToTheNextLaunch() async {
        // Settings are saved while the fleet is up, so a new spec has to be picked up
        // by the next start of that service rather than at the next app launch.
        let runner = FakeServiceRunner()
        let supervisor = Supervisor(
            specs: ServiceSpec.defaults(configuration: .defaults),
            runner: runner,
            probe: StubHealthProbe(healthy: true),
            readinessDelayNanoseconds: 0
        )
        var configuration = ServiceConfiguration.defaults
        configuration.orchestratorPort = 8123

        await supervisor.reconfigure(specs: ServiceSpec.defaults(configuration: configuration))
        await supervisor.start(.orchestrator)

        let launched = runner.lastSpec(for: .orchestrator)
        let managed = await supervisor.services
        XCTAssertEqual(launched?.environment["SOTTO_ORCH_PORT"], "8123")
        XCTAssertEqual(managed, ManagedService.requiredServices)
    }
}
