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
        {"models": [{"name": "gemma4:26b", "size": 17200000000, "modified_at": null}],
         "active": "gemma4:26b",
         "loaded": [{"name": "gemma4:26b", "size_vram": null, "expires_at": null}]}
        """])
        let service = OrchestratorModelsService(client: makeClient(transport))

        let catalog = try await service.catalog()

        #expect(catalog.models.map(\.name) == ["gemma4:26b"])
        #expect(catalog.active == "gemma4:26b")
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
}
