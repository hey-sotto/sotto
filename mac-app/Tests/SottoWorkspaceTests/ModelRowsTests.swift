// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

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
    func recommendedComesFromTheServer() async throws {
        // A packaged baseline for "x" whose own verdict says recommended: before #418
        // having a baseline is what made a row Recommended.
        let directory = try makeBaselineDirectory(tag: "x")
        defer { try? FileManager.default.removeItem(at: directory) }
        let baselines = PackagedBaselines(directoryURL: directory)
        #expect(baselines.baseline(forTag: "x")?.verdict?.code == "recommended")
        let service = FakeModelsService()
        service.catalog = makeCatalog(
            [makeInstalledModel("r"), makeInstalledModel("x")],
            active: "x",
            recommended: "r"
        )
        let model = ModelsModel(service: service)

        await model.load()

        // The server's `recommended` wins over the baseline.
        #expect(model.rows.filter(\.isRecommended).map(\.tag) == ["r"])
        #expect(model.rows.first { $0.tag == "x" }?.isRecommended == false)
    }

    @Test("the model in use always has a row, even when it is not installed")
    func anUninstalledActiveModelHasARow() async {
        let service = FakeModelsService()
        service.catalog = makeCatalog([makeInstalledModel("a")], active: "gone", recommended: "r")
        let model = ModelsModel(service: service)

        await model.load()

        #expect(model.rows.map(\.tag) == ["r", "gone", "a"])
        let gone = model.rows.first { $0.tag == "gone" }
        #expect(gone?.isInUse == true)
        #expect(gone?.installed == nil)
        #expect(gone?.verdictLine == "Not installed")
        // The selection lands on the model every turn actually runs on.
        #expect(model.selection == "gone")
    }

    @Test("the badges are one spoken phrase")
    func badgesSpeakOnce() {
        let both = ModelRow(tag: "r", installed: nil, isRecommended: true, isInUse: true, evaluation: nil)
        let none = ModelRow(tag: "a", installed: nil, isRecommended: false, isInUse: false, evaluation: nil)
        #expect(ModelBadges.spokenLabel(both) == "Recommended, In use")
        #expect(ModelBadges.spokenLabel(none) == nil)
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

/// Writes one packaged baseline for `tag`, whose own verdict says recommended, into a
/// fresh temporary directory.
private func makeBaselineDirectory(tag: String) throws -> URL {
    let directory = FileManager.default.temporaryDirectory
        .appendingPathComponent("ModelRowsTests-\(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    let json = """
    {"suite_version":"v1","model_tag":"\(tag)","think_modes":["off"],\
    "host_label":"reference-host","generated_at":"2026-08-13T00:00:00Z","dimensions":[],\
    "latency_authoritative":false,"verdict":{"code":"recommended","summary":"Recommended"},"notes":[]}
    """
    try json.write(to: directory.appendingPathComponent("baseline.json"), atomically: true, encoding: .utf8)
    return directory
}
