// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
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

    @Test("a fired verdict reads pass/fail, and one that never fired reads as not applicable")
    func verdictPresentation() throws {
        let passed = try EvalVerdictPresentation(for: makeVerdict(fired: true, passed: true))
        #expect(passed.label == "Passed")
        #expect(passed.color == SottoColor.teal)

        let failed = try EvalVerdictPresentation(for: makeVerdict(fired: true, passed: false))
        #expect(failed.label == "Failed")
        #expect(failed.color == SottoColor.peach)

        let notFired = try EvalVerdictPresentation(for: makeVerdict(fired: false, passed: nil))
        #expect(notFired.label == "Not applicable")
        #expect(notFired.color == SottoColor.slate)
    }

    @Test("a fired verdict with no passed value reads as not applicable, not failed")
    func verdictPresentationFiredWithNilPassed() throws {
        // By contract `passed` is nil only when `fired` is false. A fired verdict with
        // a nil `passed` is a defensive case, but mapping it to "Failed" would read as
        // a real failed check rather than the shape mismatch it actually is.
        let fired = try EvalVerdictPresentation(for: makeVerdict(fired: true, passed: nil))
        #expect(fired.label == "Not applicable")
        #expect(fired.color == SottoColor.slate)
    }
}

/// Decodes a minimal `EvalVerdict`, since the type carries no public memberwise
/// initializer outside `OrchestratorClient`.
private func makeVerdict(fired: Bool, passed: Bool?) throws -> EvalVerdict {
    let passedField = passed.map(String.init) ?? "null"
    let json = """
    {"name":"fast_fit","fired":\(fired),"passed":\(passedField),"rationale":"because"}
    """
    return try JSONDecoder().decode(EvalVerdict.self, from: Data(json.utf8))
}
