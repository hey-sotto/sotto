// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The eval half of the Models surface: progress, how a run ends, and cancellation.
/// Mirrors `ModelsDownloadTests`.
@MainActor
@Suite("Models eval")
struct ModelsEvalTests {
    @Test("an eval run reports progress and lands on the report when it succeeds")
    func evalRunsToCompletion() async throws {
        let service = FakeModelsService()
        let report = try makeSampleReport()
        service.evalScript = try [
            .progress(makeSampleProgress(done: 1, total: 2)),
            .progress(makeSampleProgress(done: 2, total: 2)),
            .report(report),
        ]
        let model = ModelsModel(service: service)

        model.startEval("gemma4:26b-mlx")
        await model.evalTask?.value

        #expect(service.evaluated.map(\.model) == ["gemma4:26b-mlx"])
        // A default run must omit dimensions (nil), not send an empty array: the
        // server only substitutes its full default dimension set when the key is
        // absent, and a present `[]` scores nothing.
        #expect(service.evaluated.first?.dimensions == nil)
        #expect(model.eval?.tag == "gemma4:26b-mlx")
        #expect(model.eval?.state == .finished(report))
        #expect(model.eval?.fraction == 1)
        #expect(model.errorMessage == nil)
    }

    @Test("progress carries the fraction the pane draws its bar from")
    func evalCarriesFraction() async throws {
        let service = FakeModelsService()
        service.evalScript = try [makeSampleProgress(done: 1, total: 4)].map(EvalEvent.progress)
        service.parksEval = true
        let model = ModelsModel(service: service)

        model.startEval("gemma4:26b-mlx")
        await settle { model.eval?.fraction == 0.25 }

        #expect(model.eval?.fraction == 0.25)
        #expect(model.eval?.state == .running)
        service.finishEval()
        await model.evalTask?.value
    }

    @Test("a stream failure fails the run and says why")
    func evalFailsOnAThrownStream() async {
        let service = FakeModelsService()
        service.evalFailure = OrchestratorError.transport("connection reset")
        let model = ModelsModel(service: service)

        model.startEval("gemma4:26b-mlx")
        await model.evalTask?.value

        guard case let .failed(message) = model.eval?.state else {
            Issue.record("expected a failed state, got \(String(describing: model.eval?.state))")
            return
        }
        #expect(message.contains("connection reset"))
        #expect(model.errorMessage?.contains("connection reset") == true)
    }

    @Test("a stream that ends with no report is a failed run, not a finished one")
    func evalThatEndsWithoutAReportFails() async throws {
        let service = FakeModelsService()
        service.evalScript = try [.progress(makeSampleProgress(done: 1, total: 4))]
        let model = ModelsModel(service: service)

        model.startEval("gemma4:26b-mlx")
        await model.evalTask?.value

        guard case .failed = model.eval?.state else {
            Issue.record("expected a failed state, got \(String(describing: model.eval?.state))")
            return
        }
        #expect(model.errorMessage != nil)
    }

    @Test("a second eval run is refused while one is running")
    func oneEvalAtATime() async {
        let service = FakeModelsService()
        service.parksEval = true
        let model = ModelsModel(service: service)
        model.startEval("gemma4:26b-mlx")
        await settle { !service.evaluated.isEmpty }

        model.startEval("gemma4:31b")

        #expect(service.evaluated.map(\.model) == ["gemma4:26b-mlx"])
        #expect(model.eval?.tag == "gemma4:26b-mlx")
        service.finishEval()
        await model.evalTask?.value
    }

    @Test("a blank tag is refused before a request goes out")
    func blankTagIsRefused() {
        let service = FakeModelsService()
        let model = ModelsModel(service: service)

        model.startEval("   ")

        #expect(service.evaluated.isEmpty)
        #expect(model.eval == nil)
    }

    @Test("cancelling an eval run tears the stream down and marks it cancelled")
    func cancellingAnEval() async {
        let service = FakeModelsService()
        service.parksEval = true
        let model = ModelsModel(service: service)
        model.startEval("gemma4:26b-mlx")
        await settle { !service.evaluated.isEmpty }

        model.cancelEval()
        await model.evalTask?.value

        #expect(service.evalTerminated)
        #expect(model.eval?.state == .cancelled)
        // A run the human stopped is not a failure worth an error banner.
        #expect(model.errorMessage == nil)
    }

    @Test("an eval run can be started again once the previous one has ended")
    func aFinishedEvalReleasesTheSlot() async throws {
        let service = FakeModelsService()
        service.evalScript = try [.report(makeSampleReport())]
        let model = ModelsModel(service: service)
        model.startEval("gemma4:26b-mlx")
        await model.evalTask?.value

        model.startEval("gemma4:31b")
        await model.evalTask?.value

        #expect(service.evaluated.map(\.model) == ["gemma4:26b-mlx", "gemma4:31b"])
    }
}

/// Decodes a minimal `EvalProgress` line, since the type carries no public
/// memberwise initializer outside `OrchestratorClient`.
private func makeSampleProgress(done: Int, total: Int) throws -> EvalProgress {
    let json = """
    {"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text",\
    "tier":"fast","think":"off"},"rate":1.0,"done":\(done),"total":\(total)}
    """
    return try JSONDecoder().decode(EvalProgress.self, from: Data(json.utf8))
}

/// Decodes a minimal `EvalReport`, for the same reason.
private func makeSampleReport() throws -> EvalReport {
    let json = """
    {"suite_version":"v1","model_tag":"gemma4:26b-mlx","role_under_test":"fast",\
    "tiers_run":["fast"],"think_modes":["off"],"host_label":"local",\
    "generated_at":"2026-08-13T00:00:00Z","dimensions":[],"verdicts":[],\
    "latency_authoritative":true,"notes":[]}
    """
    return try JSONDecoder().decode(EvalReport.self, from: Data(json.utf8))
}
