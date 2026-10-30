// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Models model")
struct ModelsModelTests {
    // MARK: - Loading

    @Test("load lists the installed models by name, with the model in use and the resident set")
    func loadListsTheCatalog() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:31b"), makeInstalledModel("gemma4:26b")],
            active: "gemma4:26b",
            recommended: "gemma4:26b",
            loaded: [makeResidentModel("gemma4:26b")]
        )
        let model = ModelsModel(service: service)

        await model.load()

        // Sorted by tag: the backend returns them newest-modified first, which shuffles
        // the picker under the human every time a model is touched.
        #expect(model.installed.map(\.name) == ["gemma4:26b", "gemma4:31b"])
        #expect(model.active == "gemma4:26b")
        #expect(model.recommended == "gemma4:26b")
        #expect(model.evaluationsURL == testEvaluationsURL)
        #expect(model.isResident("gemma4:26b"))
        #expect(!model.isResident("gemma4:31b"))
        #expect(model.selection == "gemma4:26b")
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("an empty catalog opens the recommended row and is not an error")
    func loadWithNoModels() async {
        let model = ModelsModel(service: FakeModelsService())

        await model.load()

        #expect(model.installed.isEmpty)
        // The recommended model is a row even with nothing on disk, so a fresh mini
        // shows what to download rather than an empty list.
        #expect(model.rows.map(\.tag) == ["gemma4:26b-mlx"])
        #expect(model.selection == "gemma4:26b-mlx")
        // The open row is the recommended one even though nothing is on disk, so the
        // detail can offer its download rather than reading "No model open".
        #expect(model.selectedRow?.tag == "gemma4:26b-mlx")
        #expect(model.selectedRow?.installed == nil)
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

    @Test("a reload keeps the open model rather than jumping back to the model in use")
    func reloadKeepsTheSelection() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:26b"), makeInstalledModel("gemma4:31b")],
            active: "gemma4:26b"
        )
        let model = ModelsModel(service: service)
        await model.load()
        model.select("gemma4:31b")

        await model.reload()

        #expect(model.selection == "gemma4:31b")
        #expect(service.catalogCalls == 2)
    }

    @Test("a reload picks up a model switched elsewhere")
    func reloadReadsAFreshCatalog() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:26b"), makeInstalledModel("gemma4:31b")],
            active: "gemma4:31b"
        )

        await model.reload()

        #expect(model.active == "gemma4:31b")
        #expect(model.headerText == "Sotto is using gemma4:31b")
        #expect(model.phase == .idle)
    }

    @Test("a model that is gone from the catalog gives the selection back to the model in use")
    func reloadDropsAMissingSelection() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:26b"), makeInstalledModel("gemma4:31b")],
            active: "gemma4:26b"
        )
        let model = ModelsModel(service: service)
        await model.load()
        model.select("gemma4:31b")
        service.catalog = makeCatalog([makeInstalledModel("gemma4:26b")], active: "gemma4:26b")

        await model.load()

        #expect(model.selection == "gemma4:26b")
    }

    @Test("with no row for the model in use the selection falls back to the recommended one")
    func selectionFallsBackToTheRecommendedModel() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("a"), makeInstalledModel("r")],
            active: "gone",
            recommended: "r"
        )
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.selection == "r")
    }

    // MARK: - Picking and pinning

    @Test("picking a model pins it and re-reads the catalog so residency is honest")
    func pickingAModelPinsIt() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("gemma4:31b")])
        let model = ModelsModel(service: service)
        await model.load()
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:31b")],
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
        service.catalog = makeCatalog([makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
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
        service.catalog = makeCatalog([makeInstalledModel("gemma4:26b")], active: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()

        await model.use("gemma4:26b")

        #expect(service.activeRequests.isEmpty)
    }

    // MARK: - Evaluating

    @Test("a finished evaluation re-reads the catalog")
    func evalRefreshesCatalog() async throws {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("gemma4:31b")])
        let model = ModelsModel(service: service)
        await model.load()
        let verdict = ModelEvaluation(verdict: "comparable", summary: "Comparable to the recommended model")
        service.catalog = makeCatalog([makeInstalledModel("gemma4:31b", evaluation: verdict)])
        service.evalScript = try [.report(makeVerdictReport())]

        model.startEval("gemma4:31b")
        await model.evalTask?.value

        // The run saved this Mac's own verdict server-side, so the row shows it now.
        #expect(service.catalogCalls == 2)
        #expect(model.rows.first { $0.tag == "gemma4:31b" }?.verdictLine == "Comparable to the recommended model")
    }

    @Test("a failed re-read after a finished evaluation keeps the last catalog quietly")
    func evalRefreshFailureIsQuiet() async throws {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("gemma4:31b")], active: "gemma4:31b")
        let model = ModelsModel(service: service)
        await model.load()
        service.catalogFailure = OrchestratorError.transport("connection refused")
        service.evalScript = try [.report(makeVerdictReport())]

        model.startEval("gemma4:31b")
        await model.evalTask?.value

        // The run itself succeeded and its scorecard is on screen; a banner about the
        // follow-up read would read as the evaluation failing.
        #expect(service.catalogCalls == 2)
        #expect(model.errorMessage == nil)
        #expect(model.installed.map(\.name) == ["gemma4:31b"])
        #expect(model.headerText == "Sotto is using gemma4:31b")
        guard case .finished = model.eval?.state else {
            Issue.record("the eval did not finish")
            return
        }
    }

    @Test("a slow catalog read that lands late does not overwrite a newer one")
    func aLateCatalogReadIsDropped() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("stale:1")])
        service.parksCatalog = true
        let model = ModelsModel(service: service)
        let slow = Task { await model.load() }
        await settle { service.catalogCalls == 1 }

        service.parksCatalog = false
        service.catalog = makeCatalog([makeInstalledModel("fresh:1")])
        await model.load()
        service.releaseCatalog()
        await slow.value

        // The pane's own `task` and the toolbar's Refresh can overlap, and the older
        // answer arriving last would repaint the list with models that moved on.
        #expect(model.installed.map(\.name) == ["fresh:1"])
    }
}

/// The rows the pane lists: which model leads, and what each one is marked with.
@MainActor
@Suite("Model rows")
struct ModelRowsTests {
    @Test("rows put the recommended model first even when it is not installed")
    func rowsPutTheRecommendedModelFirstEvenWhenNotInstalled() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("b"), makeInstalledModel("a")],
            active: "a",
            recommended: "r"
        )
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.rows.map(\.tag) == ["r", "a", "b"])
        #expect(model.rows[0].installed == nil && model.rows[0].verdictLine == "Not installed")
        #expect(model.rows[0].isRecommended)
        #expect(model.rows.first { $0.tag == "a" }?.isInUse == true)
        #expect(model.rows.first { $0.tag == "b" }?.isInUse == false)
    }

    @Test("an installed recommended model is listed once, first")
    func anInstalledRecommendedModelIsListedOnce() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("b"), makeInstalledModel("r"), makeInstalledModel("a")],
            active: "r",
            recommended: "r"
        )
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.rows.map(\.tag) == ["r", "a", "b"])
        #expect(model.rows[0].installed?.name == "r")
        #expect(model.rows[0].isRecommended && model.rows[0].isInUse)
    }

    @Test("an unevaluated model reads Not evaluated")
    func unevaluatedRow() async {
        let service = FakeModelsService()
        let verdict = ModelEvaluation(verdict: "weaker", summary: "Usable, weaker than the recommended model")
        service.catalog = makeCatalog(
            [makeInstalledModel("a"), makeInstalledModel("b", evaluation: verdict)],
            active: "a",
            recommended: "a"
        )
        let model = ModelsModel(service: service)

        await model.load()

        let unevaluated = model.rows.first { $0.tag == "a" }
        #expect(unevaluated?.evaluation == nil)
        #expect(unevaluated?.verdictLine == "Not evaluated")
        // The summary is the server's sentence, rendered as sent.
        let evaluated = model.rows.first { $0.tag == "b" }
        #expect(evaluated?.evaluation == verdict)
        #expect(evaluated?.verdictLine == "Usable, weaker than the recommended model")
    }

    @Test("only the server's recommended tag is marked Recommended, not every packaged baseline")
    func recommendedComesFromTheServer() async {
        let service = FakeModelsService()
        // Both have packaged baselines after #415; only the server's pick is recommended.
        service.catalog = makeCatalog(
            [makeInstalledModel("r"), makeInstalledModel("x")],
            active: "x",
            recommended: "r"
        )
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.rows.filter(\.isRecommended).map(\.tag) == ["r"])
    }

    @Test("selecting the recommended model that is not installed opens its row")
    func selectingAnUninstalledRecommendedModel() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("a")], active: "a", recommended: "r")
        let model = ModelsModel(service: service)
        await model.load()

        model.select("r")

        #expect(model.selectedRow?.tag == "r")
        #expect(model.selectedRow?.isRecommended == true)
        #expect(model.selectedRow?.installed == nil)
    }

    @Test("the header names the model in use")
    func headerNamesTheModel() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog(active: "gemma4:26b-mlx")
        let model = ModelsModel(service: service)
        #expect(model.headerText == nil)

        await model.load()

        #expect(model.headerText == "Sotto is using gemma4:26b-mlx")
    }
}

/// Decodes a report carrying a verdict, since `EvalReport` has no public memberwise
/// initializer outside `OrchestratorClient`.
private func makeVerdictReport() throws -> EvalReport {
    let json = """
    {"suite_version":"v1","model_tag":"gemma4:31b","think_modes":["off"],"host_label":"local",\
    "generated_at":"2026-08-13T00:00:00Z","dimensions":[],"latency_authoritative":true,\
    "verdict":{"code":"comparable","summary":"Comparable to the recommended model"},"notes":[]}
    """
    return try JSONDecoder().decode(EvalReport.self, from: Data(json.utf8))
}
