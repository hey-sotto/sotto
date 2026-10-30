// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// Switching the model in use, and following the model each reply was served with, so
/// the header never names a model the server is not running.
@MainActor
@Suite("Models model: switching")
struct ModelsSwitchTests {
    @Test("a failed switch re-reads the catalog, so the header and In use follow the server")
    func aFailedSwitchResyncs() async {
        let service = FakeModelsService()
        let tags = [makeInstalledModel("a:1b"), makeInstalledModel("b:1b")]
        service.catalog = makeCatalog(tags, active: "a:1b", recommended: "a:1b")
        let model = ModelsModel(service: service)
        await model.load()
        // The server switched, but the answer was lost on the way back.
        service.activeFailure = OrchestratorError.transport("connection reset")
        service.catalog = makeCatalog(tags, active: "b:1b", recommended: "a:1b")

        await model.use("b:1b")

        #expect(model.errorMessage != nil)
        #expect(model.active == "b:1b")
        #expect(model.headerText == "Sotto is using b:1b")
        #expect(model.rows.filter(\.isInUse).map(\.tag) == ["b:1b"])
        #expect(model.phase == .idle)
    }

    @Test("a catalog read started before a switch cannot overwrite the confirmed model")
    func aStaleReadCannotUndoASwitch() async {
        let service = FakeModelsService()
        let tags = [makeInstalledModel("a:1b"), makeInstalledModel("b:1b")]
        service.catalog = makeCatalog(tags, active: "a:1b")
        service.parksCatalog = true
        let model = ModelsModel(service: service)
        let stale = Task { await model.load() }
        await settle { service.catalogCalls == 1 }

        service.parksCatalog = false
        service.catalog = makeCatalog(tags, active: "b:1b")
        await model.use("b:1b")
        service.releaseCatalog()
        await stale.value

        #expect(service.activeRequests == ["b:1b"])
        #expect(model.active == "b:1b")
        #expect(model.headerText == "Sotto is using b:1b")
    }

    @Test("a second switch while one is in flight is ignored")
    func aSecondSwitchWaits() async {
        let service = FakeModelsService()
        let tags = [makeInstalledModel("a:1b"), makeInstalledModel("b:1b"), makeInstalledModel("c:1b")]
        service.catalog = makeCatalog(tags, active: "a:1b")
        let model = ModelsModel(service: service)
        await model.load()
        service.parksActive = true

        let first = Task { await model.use("b:1b") }
        await settle { service.activeRequests.count == 1 }
        await model.use("c:1b")
        service.catalog = makeCatalog(tags, active: "b:1b")
        service.releaseActive()
        await first.value

        #expect(service.activeRequests == ["b:1b"])
        #expect(model.active == "b:1b")
    }
}

@MainActor
@Suite("Models model: served models")
struct ModelsServedTests {
    @Test("a reply's served model becomes the model in use and refreshes the catalog")
    func aServedModelIsApplied() async {
        let service = FakeModelsService()
        let tags = [makeInstalledModel("a:1b"), makeInstalledModel("b:1b")]
        service.catalog = makeCatalog(tags, active: "a:1b")
        let feed = ServedModels()
        let model = ModelsModel(service: service, servedModels: feed)
        await model.load()
        service.catalog = makeCatalog(tags, active: "b:1b", loaded: [makeResidentModel("b:1b")])

        feed.report("b:1b")

        // Applied at once, from the reply itself.
        #expect(model.active == "b:1b")
        #expect(model.headerText == "Sotto is using b:1b")
        // The resident set moved with the switch, so one quiet read follows.
        await settle { service.catalogCalls == 2 && model.isResident("b:1b") }
        #expect(model.isResident("b:1b"))
        #expect(model.active == "b:1b")
    }

    @Test("a served model drops a catalog read that started before the reply")
    func aServedModelDropsAnInFlightRead() async {
        let service = FakeModelsService()
        let tags = [makeInstalledModel("a:1b"), makeInstalledModel("b:1b")]
        service.catalog = makeCatalog(tags, active: "a:1b")
        service.parksCatalog = true
        let feed = ServedModels()
        let model = ModelsModel(service: service, servedModels: feed)
        let stale = Task { await model.load() }
        await settle { service.catalogCalls == 1 }

        service.parksCatalog = false
        service.catalog = makeCatalog(tags, active: "b:1b")
        feed.report("b:1b")
        await settle { service.catalogCalls == 2 && !model.installed.isEmpty }
        service.releaseCatalog()
        await stale.value

        #expect(model.active == "b:1b")
        #expect(model.installed.map(\.name) == ["a:1b", "b:1b"])
    }
}
