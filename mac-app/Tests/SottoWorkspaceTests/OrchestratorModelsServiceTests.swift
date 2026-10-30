// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@Suite("Orchestrator models service")
struct OrchestratorModelsServiceTests {
    /// A client wired to a scripted transport, with a fixed peer identity.
    private func makeClient(_ transport: ScriptedTransport) -> OrchestratorClient {
        OrchestratorClient(peer: StaticPeerIdentity("mac"), transport: transport)
    }

    @Test("the catalog is one unpaginated read of the management shape")
    func catalogRead() async throws {
        let transport = ScriptedTransport(json: ["""
        {"models": [{"name": "gemma4:26b", "size": 17200000000, "modified_at": null,
                     "evaluation": {"verdict": "weaker", "summary": "Usable, weaker than the recommended model"}}],
         "active": "gemma4:26b",
         "recommended": "gemma4:26b-mlx",
         "evaluations_url": "https://sotto.doyled-it.com/evaluations.html",
         "loaded": [{"name": "gemma4:26b", "size_vram": null, "expires_at": null}]}
        """])
        let service = OrchestratorModelsService(client: makeClient(transport))

        let catalog = try await service.catalog()

        #expect(catalog.models.map(\.name) == ["gemma4:26b"])
        #expect(catalog.active == "gemma4:26b")
        #expect(catalog.recommended == "gemma4:26b-mlx")
        #expect(catalog.models.first?.evaluation?.verdict == "weaker")
        #expect(catalog.loaded.map(\.name) == ["gemma4:26b"])
        #expect(transport.urls.count == 1)
        #expect(transport.urls[0].path == "/v1/models")
    }

    @Test("picking a model posts to the active route")
    func setActiveForwards() async throws {
        let transport = ScriptedTransport(json: [#"{"active": "gemma4:31b"}"#])
        let service = OrchestratorModelsService(client: makeClient(transport))

        let active = try await service.setActive("gemma4:31b")

        #expect(active == "gemma4:31b")
        #expect(transport.urls.map(\.path) == ["/v1/models/active"])
        #expect(transport.methods == ["POST"])
    }

    @Test("evaluate forwards the request and surfaces the client's stream")
    func evaluateForwards() async throws {
        let transport = ScriptedTransport(bodies: [])
        transport.streamLines = [
            #"{"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text","#
                + #""think":"off"},"rate":1.0,"done":1,"total":1}"#,
            #"{"type":"report","report":{"suite_version":"v1","model_tag":"gemma4:26b-mlx","#
                + #""think_modes":["off"],"host_label":"local","#
                + #""generated_at":"2026-08-13T00:00:00Z","dimensions":[],"#
                + #""latency_authoritative":true,"verdict":null,"notes":[]}}"#,
        ]
        let service = OrchestratorModelsService(client: makeClient(transport))
        let request = EvalRunRequest(
            model: "gemma4:26b-mlx",
            think: ["off"],
            samples: 8,
            dimensions: ["single_step"]
        )

        var events: [EvalEvent] = []
        for try await event in service.evaluate(request) {
            events.append(event)
        }

        #expect(events.count == 2)
        if case let .report(report) = events[1] {
            #expect(report.modelTag == "gemma4:26b-mlx")
        } else {
            Issue.record("expected a terminal report event, got \(events[1])")
        }
        #expect(transport.urls.map(\.path) == ["/v1/eval/run"])
        #expect(transport.methods == ["POST"])
    }
}
