// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Models model")
struct ModelsModelTests {
    // MARK: - Loading

    @Test("load lists the installed models by name, with the pin and the resident set")
    func loadListsTheCatalog() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(
            models: [makeInstalledModel("gemma4:31b"), makeInstalledModel("gemma4:26b")],
            active: "gemma4:26b",
            loaded: [makeResidentModel("gemma4:26b")]
        )
        let model = ModelsModel(service: service)

        await model.load()

        // Sorted by tag: the backend returns them newest-modified first, which shuffles
        // the picker under the human every time a model is touched.
        #expect(model.installed.map(\.name) == ["gemma4:26b", "gemma4:31b"])
        #expect(model.active == "gemma4:26b")
        #expect(model.isResident("gemma4:26b"))
        #expect(!model.isResident("gemma4:31b"))
        #expect(model.selection == "gemma4:26b")
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("with no pin the surface reports tier routing rather than a model")
    func loadWithNoActivePin() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")])
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.active == nil)
        #expect(model.isRouting)
        // Nothing is pinned, so the first row opens rather than nothing.
        #expect(model.selection == "gemma4:26b")
    }

    @Test("an empty catalog selects nothing and is not an error")
    func loadWithNoModels() async {
        let model = ModelsModel(service: FakeModelsService())

        await model.load()

        #expect(model.installed.isEmpty)
        #expect(model.selection == nil)
        #expect(model.errorMessage == nil)
        #expect(model.phase == .idle)
    }

    @Test("a failed catalog read surfaces a message and does not wedge the phase")
    func loadFailure() async {
        let service = FakeModelsService()
        service.catalogFailure = OrchestratorError.transport("connection refused")
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.phase == .idle)
        #expect(model.errorMessage?.contains("connection refused") == true)
    }

    @Test("a reload keeps the open model rather than jumping back to the first")
    func reloadKeepsTheSelection() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(
            models: [makeInstalledModel("gemma4:26b"), makeInstalledModel("gemma4:31b")]
        )
        let model = ModelsModel(service: service)
        await model.load()
        model.select("gemma4:31b")

        await model.load()

        #expect(model.selection == "gemma4:31b")
    }

    @Test("a model that is gone from the catalog gives the selection back to the first row")
    func reloadDropsAMissingSelection() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")])
        let model = ModelsModel(service: service)
        await model.load()
        model.select("gemma4:26b")
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:31b")])

        await model.load()

        #expect(model.selection == "gemma4:31b")
    }

    // MARK: - Picking and pinning

    @Test("picking a model pins it and re-reads the catalog so residency is honest")
    func pickingAModelPinsIt() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:31b")])
        let model = ModelsModel(service: service)
        await model.load()
        service.catalog = ModelCatalog(
            models: [makeInstalledModel("gemma4:31b")],
            active: "gemma4:31b",
            loaded: [makeResidentModel("gemma4:31b")]
        )

        await model.use("gemma4:31b")

        #expect(service.activeRequests == ["gemma4:31b"])
        #expect(model.active == "gemma4:31b")
        // The pin loads the model resident (api.md 6.1), and that is exactly the fact
        // the pane shows, so it has to come from a fresh read rather than be assumed.
        #expect(model.isResident("gemma4:31b"))
        #expect(model.phase == .idle)
    }

    @Test("a rejected pin leaves the previous active model exactly where it was")
    func aRejectedPinChangesNothing() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()
        service.activeFailure = OrchestratorError.api(
            status: 404,
            message: "backend rejected pin of 'nope'",
            type: "not_found",
            param: nil,
            code: "model_not_found"
        )

        await model.use("nope")

        // The server pins before it persists, so a rejected tag never became active
        // there either. Showing it as active here would be a lie the next turn exposes.
        #expect(model.active == "gemma4:26b")
        #expect(model.errorMessage == "backend rejected pin of 'nope'")
        #expect(model.phase == .idle)
    }

    @Test("picking the model that is already active does not re-pin it")
    func pickingTheActiveModelIsANoOp() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()

        await model.use("gemma4:26b")

        #expect(service.activeRequests.isEmpty)
    }

    @Test("handing routing back clears the pin with an explicit null")
    func restoringTierRouting() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")])

        await model.useTierRouting()

        #expect(service.activeRequests == [String?.none])
        #expect(model.active == nil)
        #expect(model.isRouting)
    }

    @Test("handing routing back when nothing is pinned sends nothing")
    func restoringRoutingWhenAlreadyRouting() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("gemma4:26b")])
        let model = ModelsModel(service: service)
        await model.load()

        await model.useTierRouting()

        #expect(service.activeRequests.isEmpty)
    }

    @Test("a slow catalog read that lands late does not overwrite a newer one")
    func aLateCatalogReadIsDropped() async {
        let service = FakeModelsService()
        service.catalog = ModelCatalog(models: [makeInstalledModel("stale:1")])
        service.parksCatalog = true
        let model = ModelsModel(service: service)
        let slow = Task { await model.load() }
        await settle { service.catalogCalls == 1 }

        service.parksCatalog = false
        service.catalog = ModelCatalog(models: [makeInstalledModel("fresh:1")])
        await model.load()
        service.releaseCatalog()
        await slow.value

        // The pane's own `task` and the toolbar's Refresh can overlap, and the older
        // answer arriving last would repaint the list with models that moved on.
        #expect(model.installed.map(\.name) == ["fresh:1"])
    }
}
