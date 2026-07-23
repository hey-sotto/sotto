// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("First-run onboarding")
struct OnboardingModelTests {
    /// A model plus the doubles behind it, so a test can assert on both ends.
    private struct Harness {
        let model: OnboardingModel
        let probe: FakeDependencyProbe
        let store: FakeOnboardingStore
    }

    private func makeModel(
        report: DependencyReport = .allSatisfied,
        completed: Bool = false
    ) -> Harness {
        let probe = FakeDependencyProbe(report: report)
        let store = FakeOnboardingStore(completed: completed)
        return Harness(model: OnboardingModel(probe: probe, store: store), probe: probe, store: store)
    }

    // MARK: - When it shows up

    @Test("a fresh install opens on the welcome step and checks the Mac")
    func firstRunPresentsAndProbes() async {
        let harness = makeModel()
        let (model, probe) = (harness.model, harness.probe)

        await model.start()

        #expect(model.isPresented)
        #expect(model.step == .welcome)
        #expect(probe.calls == 1)
        #expect(model.report?.isSatisfied == true)
    }

    @Test("an install that already did this is not asked again")
    func completedRunDoesNotPresent() async {
        let harness = makeModel(completed: true)
        let (model, probe) = (harness.model, harness.probe)

        await model.start()

        #expect(!model.isPresented)
        #expect(probe.calls == 0)
    }

    @Test("the operator can run it again from Settings")
    func reopenPresentsFromTheTop() async {
        let harness = makeModel(completed: true)
        let (model, probe) = (harness.model, harness.probe)

        await model.reopen()

        #expect(model.isPresented)
        #expect(model.step == .welcome)
        #expect(probe.calls == 1)
    }

    // MARK: - Walking the steps

    @Test("the steps run in order, forwards and back")
    func stepsAdvanceInOrder() async {
        let model = makeModel().model
        await model.start()

        #expect(model.step == .welcome)
        model.advance()
        #expect(model.step == .dependencies)
        model.advance()
        #expect(model.step == .launch)
        model.advance()
        #expect(model.step == .pairing)
        model.back()
        #expect(model.step == .launch)
        // The first step has nothing behind it.
        model.back()
        model.back()
        #expect(model.step == .welcome)
    }

    @Test("a missing dependency holds the walkthrough on the dependencies step")
    func missingDependencyBlocksAdvancing() async {
        let model = makeModel(report: .missingOllama).model
        await model.start()
        model.advance()

        #expect(model.step == .dependencies)
        #expect(!model.canAdvance)

        model.advance()
        // Advancing past a dependency the appliance cannot run without would leave the
        // operator at a "you are all set" screen that is not true.
        #expect(model.step == .dependencies)
    }

    @Test("the operator can continue anyway, having been told what is missing")
    func continueAnywayUnblocks() async {
        let model = makeModel(report: .missingOllama).model
        await model.start()
        model.advance()

        model.continueAnyway()

        #expect(model.canAdvance)
        model.advance()
        #expect(model.step == .launch)
    }

    @Test("re-checking picks up a dependency that was just installed")
    func refreshRechecks() async {
        let harness = makeModel(report: .missingOllama)
        let (model, probe) = (harness.model, harness.probe)
        await model.start()
        model.advance()
        #expect(!model.canAdvance)

        probe.report = .allSatisfied
        await model.refresh()

        #expect(probe.calls == 2)
        #expect(model.report?.isSatisfied == true)
        #expect(model.canAdvance)
    }

    @Test("an unknown check does not block, since it usually just means nothing is running yet")
    func unknownDoesNotBlock() async {
        let model = makeModel(report: .modelUnknown).model
        await model.start()
        model.advance()

        #expect(model.canAdvance)
    }

    // MARK: - Finishing

    @Test("finishing remembers that this Mac has been set up")
    func finishPersistsCompletion() async {
        let harness = makeModel()
        let (model, store) = (harness.model, harness.store)
        await model.start()

        model.finish()

        #expect(!model.isPresented)
        #expect(store.completed)
    }

    @Test("skipping counts as done, so it does not reappear at every launch")
    func skipPersistsCompletion() async {
        let harness = makeModel(report: .missingOllama)
        let (model, store) = (harness.model, harness.store)
        await model.start()

        model.skip()

        #expect(!model.isPresented)
        #expect(store.completed)
    }

    @Test("every step says what it is")
    func everyStepIsDescribed() {
        for step in OnboardingStep.allCases {
            #expect(!step.title.isEmpty)
            #expect(!step.blurb.isEmpty)
        }
    }
}

private extension DependencyReport {
    static let allSatisfied = DependencyReport(checks: DependencyID.allCases.map {
        DependencyCheck(id: $0, status: .satisfied, detail: "found")
    })

    static let missingOllama = DependencyReport(checks: DependencyID.allCases.map {
        DependencyCheck(id: $0, status: $0 == .ollama ? .missing : .satisfied, detail: "checked")
    })

    static let modelUnknown = DependencyReport(checks: DependencyID.allCases.map {
        DependencyCheck(id: $0, status: $0 == .model ? .unknown : .satisfied, detail: "checked")
    })
}
