// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
@testable import SottoWorkspace
import Testing

@Suite("Model presentation")
struct ModelPresentationTests {
    @Test("a size is rounded to the unit a human reads model weights in")
    func sizeLabels() {
        #expect(ModelListRow.sizeLabel(999) == "999 B")
        #expect(ModelListRow.sizeLabel(1500) == "1.5 KB")
        #expect(ModelListRow.sizeLabel(17_200_000_000) == "17.2 GB")
    }

    @Test("a size the backend did not report is absent, not zero")
    func missingSizeHasNoLabel() {
        // Ollama omits the field for some entries, and "0 B" would read as a broken
        // model rather than as an unreported one.
        #expect(ModelListRow.sizeLabel(nil) == nil)
        #expect(ModelListRow.sizeLabel(0) == nil)
    }

    @Test("residency is stated as the latency fact it is")
    func residencyLabels() {
        #expect(ModelListRow.residencyLabel(makeResidentModel("gemma4:26b")) == "Loaded, 16.0 GB in memory")
        #expect(ModelListRow.residencyLabel(ResidentModel(name: "gemma4:26b")) == "Loaded")
        #expect(ModelListRow.residencyLabel(nil) == "Not loaded")
    }

    @Test("an install timestamp is parsed from every shape the backend sends")
    func installTimestampParsing() throws {
        // Ollama stamps nanosecond precision with a numeric offset; the orchestrator
        // forwards it verbatim, so both that and a plain Z form have to parse.
        let plain = try #require(ModelDetailView.installDate("2026-04-02T10:00:00Z"))
        let precise = try #require(ModelDetailView.installDate("2026-04-02T10:00:00.123456789-04:00"))

        #expect(plain.timeIntervalSince1970 == 1_775_124_000)
        // To the second: the sub-second digits are noise on a "when was this installed"
        // line, so whether the parse keeps or drops them is not worth pinning.
        #expect(Int(precise.timeIntervalSince1970) == 1_775_138_400)
    }

    @Test("an absent or unreadable timestamp is nothing to show, not a crash")
    func unparseableInstallTimestamp() {
        #expect(ModelDetailView.installDate(nil) == nil)
        #expect(ModelDetailView.installDate("whenever") == nil)
    }

    @Test("a percentage is only claimed when the backend actually measured one")
    func percentLabels() {
        #expect(ModelDownloadRow.percentLabel(0.25) == "25%")
        #expect(ModelDownloadRow.percentLabel(1) == "100%")
        #expect(ModelDownloadRow.percentLabel(nil) == nil)
    }

    @Test("the active model is tinted amber and a merely resident one teal")
    func stateTints() {
        #expect(ModelListRow.stateTint(isActive: true, isResident: true) == SottoColor.amber)
        #expect(ModelListRow.stateTint(isActive: false, isResident: true) == SottoColor.teal)
        // Slate, not slateDim: a status dot needs 3:1 against the row and slateDim is 1.5:1.
        #expect(ModelListRow.stateTint(isActive: false, isResident: false) == SottoColor.slate)
    }

    @Test("verdict tints follow the palette")
    func verdictTints() {
        #expect(VerdictPresentation.tint(for: "recommended") == SottoColor.teal)
        #expect(VerdictPresentation.tint(for: "comparable") == SottoColor.teal)
        #expect(VerdictPresentation.tint(for: "above") == SottoColor.teal)
        #expect(VerdictPresentation.tint(for: "weaker") == SottoColor.amber)
        #expect(VerdictPresentation.tint(for: "not_fit_safety") == SottoColor.peach)
        #expect(VerdictPresentation.tint(for: "not_fit_latency") == SottoColor.peach)
        #expect(VerdictPresentation.tint(for: nil) == SottoColor.slate)
    }

    @Test("a verdict code this build does not know reads muted")
    func unknownVerdictIsMuted() {
        // A color would claim something the server never said.
        #expect(VerdictPresentation.tint(for: "something_new") == SottoColor.slate)
    }

    @Test("the bar is indeterminate exactly while the backend is measuring nothing")
    func downloadBarValue() {
        var download = ModelDownload(tag: "gemma4:26b")

        // Running with no byte counts: nothing to draw a percentage from, so the bar
        // says "working" rather than sitting at a zero the backend never reported.
        #expect(ModelDownloadRow.barValue(download) == nil)
        download.apply(ModelPullProgress(status: "pulling 8eeb", total: 1000, completed: 250))
        #expect(ModelDownloadRow.barValue(download) == 0.25)
        download.state = .finished
        #expect(ModelDownloadRow.barValue(download) == 1)
        download.state = .cancelled
        #expect(ModelDownloadRow.barValue(download) == 0.25)
    }

    @Test("eval progress advances fraction from done/total")
    func evalFractionAdvances() throws {
        var eval = ModelEval(tag: "gemma4:26b-mlx")
        #expect(eval.fraction == 0)

        try eval.apply(makeEvalProgress(done: 1, total: 4))
        #expect(eval.fraction == 0.25)

        try eval.apply(makeEvalProgress(done: 4, total: 4))
        #expect(eval.fraction == 1)
    }

    @Test("an eval state transitions from running to a terminal state")
    func evalStateTransitions() throws {
        var eval = ModelEval(tag: "gemma4:26b-mlx")
        #expect(eval.state == .running)

        eval.state = .cancelled
        #expect(eval.state == .cancelled)

        eval.state = .failed("boom")
        #expect(eval.state == .failed("boom"))

        let report = try makeEvalReport()
        eval.state = .finished(report)
        #expect(eval.state == .finished(report))
    }
}

/// Decodes a minimal `EvalProgress` line, since the type carries no public
/// memberwise initializer outside `OrchestratorClient`.
private func makeEvalProgress(done: Int, total: Int) throws -> EvalProgress {
    let json = """
    {"type":"progress","cell":{"dimension":"single_step","task_id":"capital_text",\
    "think":"off"},"rate":1.0,"done":\(done),"total":\(total)}
    """
    return try JSONDecoder().decode(EvalProgress.self, from: Data(json.utf8))
}

/// Decodes a minimal `EvalReport`, for the same reason.
private func makeEvalReport() throws -> EvalReport {
    let json = """
    {"suite_version":"v1","model_tag":"gemma4:26b-mlx","think_modes":["off"],\
    "host_label":"local","generated_at":"2026-08-13T00:00:00Z","dimensions":[],\
    "latency_authoritative":true,"verdict":null,"notes":[]}
    """
    return try JSONDecoder().decode(EvalReport.self, from: Data(json.utf8))
}
