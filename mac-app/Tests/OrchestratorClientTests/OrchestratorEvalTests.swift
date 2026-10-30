// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import OrchestratorClient
import XCTest

/// The eval-run NDJSON stream (`POST /v1/eval/run`, `docs/plans/2026-08-13-sotto-eval.md`
/// Phase F): a `progress` line per cell, then a terminal `report` line, mirroring the
/// `pullModel` NDJSON pattern this borrows its shape from.
final class OrchestratorEvalTests: XCTestCase {
    private func makeClient(_ transport: FakeHTTPTransport) -> OrchestratorClient {
        OrchestratorClient(
            endpoint: OrchestratorEndpoint(baseURL: URL(string: "http://127.0.0.1:8000")!),
            peer: StaticPeerIdentity("d75ae0"),
            transport: transport
        )
    }

    private func makeRequest() -> EvalRunRequest {
        EvalRunRequest(
            model: "gemma4:26b-mlx",
            think: ["off"],
            samples: 8,
            dimensions: ["single_step"]
        )
    }

    func testEvaluateYieldsOneProgressPerLineThenATerminalReport() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text","#
                + #""think":"off"},"rate":1.0,"done":1,"total":2}"#,
            #"{"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text","#
                + #""think":"off"},"rate":1.0,"done":2,"total":2}"#,
            #"{"type":"report","report":{"suite_version":"v1","model_tag":"gemma4:26b-mlx","#
                + #""think_modes":["off"],"host_label":"local","#
                + #""generated_at":"2026-08-13T00:00:00Z","dimensions":[],"latency_authoritative":true,"#
                + #""verdict":{"code":"weaker","summary":"Usable, weaker than the recommended model"},"notes":[]}}"#,
        ]])

        var events: [EvalEvent] = []
        for try await event in makeClient(transport).evaluate(makeRequest()) {
            events.append(event)
        }

        XCTAssertEqual(events.count, 3)
        guard case let .progress(first) = events[0] else {
            return XCTFail("expected a progress event, got \(events[0])")
        }
        XCTAssertEqual(first.done, 1)
        guard case let .progress(second) = events[1] else {
            return XCTFail("expected a progress event, got \(events[1])")
        }
        XCTAssertEqual(second.done, 2)
        guard case let .report(report) = events[2] else {
            return XCTFail("expected a terminal report event, got \(events[2])")
        }
        XCTAssertEqual(report.modelTag, "gemma4:26b-mlx")
        XCTAssertTrue(report.latencyAuthoritative)
        XCTAssertEqual(report.verdict?.code, "weaker")

        let recorded = await transport.requests()
        let request = try XCTUnwrap(recorded.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/eval/run")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Accept"), "application/x-ndjson")
        let body = try XCTUnwrap(request.httpBody.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertTrue(body.contains(#""model":"gemma4:26b-mlx""#), "unexpected body: \(body)")
        XCTAssertFalse(body.contains("tiers"), "unexpected body: \(body)")
    }

    func testAMidStreamErrorLineThrows() async throws {
        let transport = FakeHTTPTransport(streams: [[
            #"{"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text","#
                + #""think":"off"},"rate":1.0,"done":1,"total":2}"#,
            #"{"type":"error","message":"backend unreachable"}"#,
        ]])

        var events: [EvalEvent] = []
        do {
            for try await event in makeClient(transport).evaluate(makeRequest()) {
                events.append(event)
            }
            XCTFail("expected the error line to throw")
        } catch let OrchestratorError.api(_, message, _, _, _) {
            XCTAssertEqual(message, "backend unreachable")
        }
        XCTAssertEqual(events.count, 1)
    }

    func testAnHTTPFailureOnTheRunThrowsTheEnvelope() async throws {
        let envelope = #"{"error":{"message":"peer not trusted","type":"not_found","#
            + #""param":null,"code":"not_found"}}"#
        let transport = FakeHTTPTransport(streams: [[envelope]], streamStatus: 403)

        do {
            for try await _ in makeClient(transport).evaluate(makeRequest()) {
                XCTFail("expected the 403 to throw before any event")
            }
            XCTFail("expected the 403 to throw")
        } catch let OrchestratorError.api(status, message, _, _, _) {
            XCTAssertEqual(status, 403)
            XCTAssertEqual(message, "peer not trusted")
        }
    }
}
