// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
@testable import SottoWorkspace
import Testing

@Suite("Eval scorecard presentation")
struct EvalScorecardPresentationTests {
    @Test("a pass rate reads as strong, fair, or weak at the documented thresholds")
    func scorePresentationThresholds() {
        #expect(EvalScorePresentation.for(rate: 1.0).label == "strong")
        #expect(EvalScorePresentation.for(rate: 1.0).color == SottoColor.teal)
        #expect(EvalScorePresentation.for(rate: 0.99).label == "strong")

        #expect(EvalScorePresentation.for(rate: 0.98).label == "fair")
        #expect(EvalScorePresentation.for(rate: 0.98).color == SottoColor.amber)
        #expect(EvalScorePresentation.for(rate: 0.85).label == "fair")

        #expect(EvalScorePresentation.for(rate: 0.84).label == "weak")
        #expect(EvalScorePresentation.for(rate: 0.84).color == SottoColor.peach)
        #expect(EvalScorePresentation.for(rate: 0).label == "weak")
    }

    @Test("a verdict is tinted by what it says about the model")
    func verdictTints() {
        #expect(VerdictTint.color(for: "recommended") == SottoColor.teal)
        #expect(VerdictTint.color(for: "comparable") == SottoColor.teal)
        #expect(VerdictTint.color(for: "above") == SottoColor.teal)
        #expect(VerdictTint.color(for: "weaker") == SottoColor.amber)
        #expect(VerdictTint.color(for: "not_fit_safety") == SottoColor.peach)
        #expect(VerdictTint.color(for: "not_fit_latency") == SottoColor.peach)
    }

    @Test("no verdict, or one this build does not know, reads muted")
    func missingVerdictIsMuted() {
        #expect(VerdictTint.color(for: nil) == SottoColor.slate)
        #expect(VerdictTint.color(for: "something_new") == SottoColor.slate)
    }
}
