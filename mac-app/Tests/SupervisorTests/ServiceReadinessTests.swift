// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import TransportClient
import XCTest

/// Tests for the per-service readiness contract.
///
/// Before this, only Ollama had a real readiness endpoint and the other four services
/// were supervised for liveness alone: an orchestrator that had crashed into a
/// non-serving state still read as `running` because its process was alive. Every
/// service now carries a real check, and the two shapes a check can take (an HTTP
/// endpoint, the sidecar's control-socket `status`) are exercised here.
final class ServiceReadinessTests: XCTestCase {
    func testEveryManagedServiceCarriesARealReadinessCheck() {
        // Liveness-only supervision is no longer the default for anything: a live
        // process that cannot serve is exactly the failure an operator needs surfaced.
        for spec in ServiceSpec.all {
            XCTAssertNotEqual(
                spec.readiness, .liveness,
                "\(spec.service) still has no real readiness check"
            )
        }
    }

    func testOrchestratorProbesLivenessRatherThanModelReadiness() throws {
        // `/health` is peer-exempt (api.md sections 3 and 4), so a loopback probe with
        // no X-Sotto-Peer header is answered. `/health/ready` is deliberately NOT used:
        // it calls the model backend, so a down Ollama would make the orchestrator read
        // unhealthy and the supervisor would restart the wrong service, in a loop.
        XCTAssertEqual(
            ServiceSpec.default(for: .orchestrator).readiness,
            try httpCheck("http://127.0.0.1:8000/health")
        )
    }

    func testSpeechServicesProbeTheirDocumentedHealthEndpoints() throws {
        // Both recognizers speak the same OpenAI transcription shape plus GET /health
        // (server/stt/README.md), and Kokoro-FastAPI answers GET /health on 8880. The
        // ports are the ones the orchestrator dials (config-and-secrets.md section 10).
        XCTAssertEqual(
            ServiceSpec.default(for: .parakeet).readiness,
            try httpCheck("http://127.0.0.1:8001/health")
        )
        XCTAssertEqual(
            ServiceSpec.default(for: .kokoro).readiness,
            try httpCheck("http://127.0.0.1:8880/health")
        )
    }

    func testSidecarReadinessIsAControlSocketStatusCall() {
        // The sidecar has no HTTP surface, so its readiness is the control-socket
        // `status` call (transport.md section 2.6) on the canonical socket it listens on.
        XCTAssertEqual(
            ServiceSpec.default(for: .sidecar).readiness,
            .control(socketPath: SidecarConstants.defaultSocketPath)
        )
    }

    func testSlowStartingServicesGetAGenerousReadinessWindow() {
        // The orchestrator pins and loads the active model inside its FastAPI lifespan,
        // so `GET /health` cannot answer for tens of seconds on a cold start; the speech
        // services load their own models. Before this, those services were liveness-only
        // and simply ran. Giving them a real check with the old five-second window would
        // have the supervisor SIGTERM a perfectly healthy orchestrator mid-load and paint
        // it failed. The container stack allows the same probe 20 s plus 5 retries at
        // 10 s (server/docker-compose.yml), so these are not out of line.
        XCTAssertGreaterThanOrEqual(ServiceSpec.default(for: .orchestrator).readinessTimeout, 60)
        XCTAssertGreaterThanOrEqual(ServiceSpec.default(for: .parakeet).readinessTimeout, 60)
        XCTAssertGreaterThanOrEqual(ServiceSpec.default(for: .kokoro).readinessTimeout, 60)
        XCTAssertGreaterThanOrEqual(ServiceSpec.default(for: .sidecar).readinessTimeout, 15)
        XCTAssertGreaterThanOrEqual(ServiceSpec.default(for: .ollama).readinessTimeout, 15)
    }

    func testTheReadinessWindowComesFromTheSpecNotAFixedAttemptCount() async {
        // Six polls at 50 ms is 300 ms of window, so a spec allowing 400 ms rides out a
        // service that only answers on the sixth poll.
        let probe = SequencedHealthProbe([false, false, false, false, false, true])
        let spec = ServiceSpec(
            service: .orchestrator,
            executable: "sotto-orchestrator",
            readiness: .http(URL(fileURLWithPath: "/unused")),
            readinessTimeout: 0.4
        )
        let supervisor = Supervisor(
            specs: [spec],
            runner: FakeServiceRunner(),
            probe: probe,
            readinessDelayNanoseconds: 50_000_000
        )

        await supervisor.start(.orchestrator)

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .running)
    }

    func testAServiceThatNeverAnswersInsideItsWindowFails() async {
        let probe = StubHealthProbe(healthy: false)
        let spec = ServiceSpec(
            service: .orchestrator,
            executable: "sotto-orchestrator",
            readiness: .http(URL(fileURLWithPath: "/unused")),
            readinessTimeout: 0.1
        )
        let supervisor = Supervisor(
            specs: [spec],
            runner: FakeServiceRunner(),
            probe: probe,
            readinessDelayNanoseconds: 50_000_000
        )

        await supervisor.start(.orchestrator)

        let state = await supervisor.state(of: .orchestrator)
        XCTAssertEqual(state, .failed)
    }

    func testProbeTreatsAnExplicitLivenessCheckAsReady() async {
        // `.liveness` stays in the vocabulary for an operator-defined spec with no
        // endpoint; it means "an alive process is ready" and must never call out.
        let reader = FakeSidecarStatusReader(bound: false)
        let probe = ServiceHealthProbe(sidecarStatus: reader)

        let ready = await probe.isHealthy(.liveness)

        XCTAssertTrue(ready)
        XCTAssertEqual(reader.calls, 0, "a liveness check must not touch the socket")
    }

    func testProbeDelegatesControlChecksToTheSidecarStatusReader() async {
        let reader = FakeSidecarStatusReader(bound: true)
        let probe = ServiceHealthProbe(sidecarStatus: reader)

        let ready = await probe.isHealthy(.control(socketPath: "/tmp/sotto-test.sock"))

        XCTAssertTrue(ready)
        XCTAssertEqual(reader.paths, ["/tmp/sotto-test.sock"])
    }

    func testProbeReportsAnUnboundSidecarAsUnhealthy() async {
        // A sidecar process that is up but whose iroh endpoint never bound cannot carry
        // a single byte from the phone, which is precisely the state liveness missed.
        let reader = FakeSidecarStatusReader(bound: false)
        let probe = ServiceHealthProbe(sidecarStatus: reader)

        let ready = await probe.isHealthy(.control(socketPath: "/tmp/sotto-test.sock"))

        XCTAssertFalse(ready)
    }

    // MARK: - Helpers

    /// An `.http` check built from a literal, without a force unwrap.
    private func httpCheck(_ string: String) throws -> ReadinessCheck {
        let url = try XCTUnwrap(URL(string: string))
        return .http(url)
    }
}
