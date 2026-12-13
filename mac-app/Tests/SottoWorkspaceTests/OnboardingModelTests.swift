// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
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
        #expect(model.step == .model)
        model.advance()
        #expect(model.step == .launch)
        model.advance()
        #expect(model.step == .pairing)
        model.back()
        #expect(model.step == .launch)
        // The first step has nothing behind it.
        model.back()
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
        #expect(model.step == .model)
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

    // MARK: - The model step

    private struct ChoiceRig {
        let model: OnboardingModel
        let choice: ModelChoiceModel
        let picks: FakePickStore
        let puller: FakePuller
    }

    private func makeChoiceHarness(
        installed: [String]? = ["fake-model:1b"],
        recommended: String? = "fake-model:1b"
    ) -> ChoiceRig {
        let engine = FakeEngineModels(installed)
        let puller = FakePuller()
        let picks = FakePickStore()
        let choice = ModelChoiceModel(
            recommended: recommended, installed: { try await engine.list() }, puller: puller, picks: picks
        )
        let model = OnboardingModel(
            probe: FakeDependencyProbe(report: .allSatisfied),
            store: FakeOnboardingStore(completed: false),
            choice: choice
        )
        return ChoiceRig(model: model, choice: choice, picks: picks, puller: puller)
    }

    @Test("the model step is between the dependency check and always-on")
    func modelStepPosition() throws {
        let steps = OnboardingStep.allCases
        #expect(try #require(steps.firstIndex(of: .dependencies)) + 1 == steps.firstIndex(of: .model))
        #expect(try #require(steps.firstIndex(of: .model)) + 1 == steps.firstIndex(of: .launch))
        #expect(!OnboardingStep.model.title.isEmpty)
        #expect(!OnboardingStep.model.blurb.isEmpty)
    }

    @Test("Continue is held until the step has read the engine, then goes straight through")
    func continueThroughDefaults() async {
        let rig = makeChoiceHarness()
        await rig.model.start()
        rig.model.advance()
        rig.model.advance()
        #expect(rig.model.step == .model)
        // The step's view reads the engine when it appears; the model does not read on entry.
        #expect(!rig.choice.hasLoaded)
        #expect(!rig.model.canAdvance)
        await rig.choice.load()

        #expect(rig.model.canAdvance)
        rig.model.advance()
        #expect(rig.model.step == .launch)
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("a blocker set on the model step holds Continue until it clears")
    func modelStepBlocker() async {
        let rig = makeChoiceHarness()
        await rig.model.start()
        rig.model.advance()
        rig.model.advance()
        await rig.choice.load()
        #expect(rig.model.canAdvance)

        rig.model.modelStepBlocker = "Enter the proxy's full URL"
        #expect(!rig.model.canAdvance)
        rig.model.advance()
        #expect(rig.model.step == .model)
        #expect(rig.picks.saves.isEmpty)

        rig.model.modelStepBlocker = nil
        #expect(rig.model.canAdvance)
    }

    @Test("with nothing pulled and no download, Continue holds on the model step")
    func modelStepBlocks() async {
        let rig = makeChoiceHarness(installed: [])
        await rig.model.start()
        rig.model.advance()
        rig.model.advance()
        await rig.choice.load()

        #expect(!rig.model.canAdvance)
        rig.model.advance()
        #expect(rig.model.step == .model)
        #expect(rig.puller.pulled.isEmpty)
    }

    @Test("an unreachable engine does not hold the walkthrough")
    func modelStepUnknownDoesNotBlock() async {
        let rig = makeChoiceHarness(installed: nil)
        await rig.model.start()
        rig.model.advance()
        rig.model.advance()
        await rig.choice.load()
        #expect(rig.model.canAdvance)
    }

    @Test("leaving the model step writes the pick, and a failed write keeps the operator there")
    func advanceCommits() async {
        let rig = makeChoiceHarness(installed: ["fake-other:2b"], recommended: nil)
        await rig.model.start()
        rig.model.advance()
        rig.model.advance()
        await rig.choice.load()
        rig.choice.select("fake-other:2b")
        rig.picks.failure = FakePickError()

        rig.model.advance()
        #expect(rig.model.step == .model)

        rig.picks.failure = nil
        rig.model.advance()
        #expect(rig.model.step == .launch)
        #expect(rig.picks.saves == ["fake-other:2b"])
    }
}

@MainActor
@Suite("First-run web search row")
struct OnboardingWebSearchTests {
    @Test("a missing web search never blocks Continue")
    func webSearchNeverBlocks() async {
        let report = DependencyReport(checks: DependencyID.allCases.map {
            DependencyCheck(id: $0, status: $0 == .webSearch ? .missing : .satisfied, detail: "checked")
        })
        let model = OnboardingModel(probe: FakeDependencyProbe(report: report), store: FakeOnboardingStore())
        await model.start()
        model.advance()

        #expect(model.step == .dependencies)
        #expect(model.canAdvance)
        #expect(model.report?.isSatisfied == true)
    }

    @Test("Check again re-probes and picks up a SearXNG that appeared in between")
    func refreshFindsSearxng() async {
        let search = FakeSearxngProbe(result: nil)
        let probe = NativeDependencyProbe(
            locator: ExecutableLocator(trustedDirectories: []),
            installedModels: { ["fake-model:1b"] },
            savedSearxngURL: { "" },
            searxng: search
        )
        let model = OnboardingModel(probe: probe, store: FakeOnboardingStore())
        await model.start()
        #expect(model.report?.check(.webSearch)?.status == .missing)
        #expect(search.calls == 1)

        search.result = URL(string: "http://fake-search.invalid:1")
        await model.refresh()

        #expect(search.calls == 2)
        #expect(model.report?.check(.webSearch)?.status == .satisfied)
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
