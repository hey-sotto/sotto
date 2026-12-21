// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import TransportClient
import XCTest

/// Tests for the required-versus-optional split of the managed service fleet.
///
/// The appliance's required fleet is the orchestrator, the transport sidecar, and
/// Ollama. On-device STT/TTS is canonical (#242), so the Mac speech services (the recognizer,
/// Kokoro) are optional: not launched by default, and their absence is not an unhealthy
/// state.
final class ServiceFleetTests: XCTestCase {
    func testRequiredAndOptionalServicesPartitionEveryService() {
        // Every managed service is either required or optional, with no overlap, so the
        // supervisor can never leak a service out of both buckets.
        let required = Set(ManagedService.requiredServices)
        let optional = Set(ManagedService.optionalServices)
        XCTAssertEqual(required.union(optional), Set(ManagedService.allCases))
        XCTAssertTrue(required.isDisjoint(with: optional))
        XCTAssertEqual(required, [.ollama, .orchestrator, .sidecar])
        XCTAssertEqual(optional, [.recognizer, .kokoro])
        for service in ManagedService.requiredServices {
            XCTAssertTrue(service.isRequired, "\(service) should be required")
        }
        for service in ManagedService.optionalServices {
            XCTAssertFalse(service.isRequired, "\(service) should be optional")
        }
    }

    func testDefaultSpecsAreTheRequiredServicesOnly() {
        // The default fleet is required-only, so a distributed appliance launches the
        // orchestrator, sidecar, and Ollama and nothing else. The optional speech
        // services are opt-in and their absence is not an unhealthy state.
        let covered = Set(ServiceSpec.defaults.map(\.service))
        XCTAssertEqual(covered, Set(ManagedService.requiredServices))
        XCTAssertTrue(covered.isDisjoint(with: Set(ManagedService.optionalServices)))
    }

    func testOptionalSpecsCoverTheSpeechServices() {
        // Speech services are available to opt into, but never in the default fleet.
        let optional = Set(ServiceSpec.optionalDefaults.map(\.service))
        XCTAssertEqual(optional, Set(ManagedService.optionalServices))
    }

    func testAllSpecsCoverEveryManagedService() {
        // The union of required and optional specs still covers every service, so no
        // service loses a launch spec.
        let covered = Set(ServiceSpec.all.map(\.service))
        XCTAssertEqual(covered, Set(ManagedService.allCases))
    }

    func testSidecarSpecCarriesTheRequiredSocketAndStateDir() {
        // The sidecar's `listen` subcommand requires SOTTO_SIDECAR_SOCKET and
        // SOTTO_SIDECAR_STATE_DIR (no CLI defaults), so a staged sidecar launched with
        // only ["listen"] would exit immediately. The spec must supply both, and the
        // socket must be the canonical path the mac-app dials so the two agree.
        let spec = ServiceSpec.default(for: .sidecar)
        XCTAssertEqual(spec.executable, "sotto-sidecar")
        XCTAssertEqual(spec.arguments, ["listen"])
        XCTAssertEqual(spec.environment["SOTTO_SIDECAR_SOCKET"], SidecarConstants.defaultSocketPath)
        let stateDir = spec.environment["SOTTO_SIDECAR_STATE_DIR"]
        XCTAssertNotNil(stateDir)
        XCTAssertFalse(stateDir?.isEmpty ?? true)
    }

    func testOrchestratorSpecReachesTheSidecarSocket() {
        // The orchestrator is a consumer of SOTTO_SIDECAR_SOCKET (config-and-secrets.md),
        // so its spec must point at the same canonical socket the sidecar listens on.
        let spec = ServiceSpec.default(for: .orchestrator)
        XCTAssertEqual(spec.environment["SOTTO_SIDECAR_SOCKET"], SidecarConstants.defaultSocketPath)
    }

    func testEveryServiceHasADisplayName() {
        for service in ManagedService.allCases {
            XCTAssertFalse(service.displayName.isEmpty)
        }
    }

    func testOllamaSpecTargetsTheNativeMetalEndpoint() throws {
        let spec = ServiceSpec.default(for: .ollama)
        XCTAssertEqual(spec.executable, "ollama")
        XCTAssertEqual(spec.arguments, ["serve"])
        let url = try XCTUnwrap(URL(string: "http://127.0.0.1:11434/api/version"))
        XCTAssertEqual(spec.readiness, .http(url))
    }

    func testHealthSummaryIsIdleWhenEmpty() {
        XCTAssertEqual(SupervisorHealth.summarize([ServiceState]()), .idle)
    }

    func testHealthSummaryIsIdleWhenEverythingStopped() {
        XCTAssertEqual(SupervisorHealth.summarize([.stopped, .stopped]), .idle)
    }

    func testHealthSummaryIsHealthyWhenEverythingRunning() {
        XCTAssertEqual(SupervisorHealth.summarize([.running, .running, .running]), .healthy)
    }

    func testHealthSummaryFailsWhenAnyServiceFailed() {
        // A single failure dominates the summary, even amid running services.
        XCTAssertEqual(SupervisorHealth.summarize([.running, .failed, .starting]), .failed)
    }

    func testHealthSummaryIsDegradedForAPartialMixWithoutFailures() {
        XCTAssertEqual(SupervisorHealth.summarize([.running, .starting, .stopped]), .degraded)
    }

    func testEveryServiceStateHasANonEmptyLabel() {
        XCTAssertEqual(ServiceState.stopped.label, "stopped")
        XCTAssertEqual(ServiceState.starting.label, "starting")
        XCTAssertEqual(ServiceState.running.label, "running")
        XCTAssertEqual(ServiceState.failed.label, "failed")
    }
}
