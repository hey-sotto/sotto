// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("First-run model choice")
struct ModelChoiceModelTests {
    private let recommended = "fake-model:1b"
    private let other = "fake-other:2b"

    private struct Harness {
        let model: ModelChoiceModel
        let engine: FakeEngineModels
        let puller: FakePuller
        let picks: FakePickStore
    }

    private func makeHarness(
        recommended: String? = "fake-model:1b",
        installed: [String]? = ["fake-model:1b"],
        pick: String? = nil,
        brainRunning: Bool = false
    ) -> Harness {
        let engine = FakeEngineModels(installed)
        let puller = FakePuller()
        let picks = FakePickStore(pick: pick)
        let model = ModelChoiceModel(
            recommended: recommended,
            installed: { try await engine.list() },
            puller: puller,
            picks: picks,
            brainIsRunning: { brainRunning }
        )
        return Harness(model: model, engine: engine, puller: puller, picks: picks)
    }

    /// Waits for a started download to settle.
    private func settle(_ model: ModelChoiceModel) async {
        for _ in 0 ..< 200 where model.download?.isRunning != false {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 2_000_000)
        }
    }

    // MARK: - Continue through the defaults

    @Test("the recommended model, already pulled, is preselected and Continue just works")
    func recommendedPulledPreselected() async {
        let rig = makeHarness()
        await rig.model.load()

        #expect(rig.model.selection == recommended)
        #expect(rig.model.canAdvance)
        #expect(!rig.model.needsDownload)
    }

    @Test("choosing the recommended model writes nothing")
    func recommendedWritesNothing() async {
        let rig = makeHarness()
        await rig.model.load()

        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("choosing the recommended model clears a stale different pick on file")
    func recommendedClearsStalePick() async {
        let rig = makeHarness(pick: "fake-stale:9b")
        await rig.model.load()

        #expect(rig.model.commit())
        #expect(rig.picks.saves == [nil])
    }

    // MARK: - Not pulled

    @Test("the recommended model missing offers Download and blocks Continue when nothing is pulled")
    func nothingPulledBlocks() async {
        let rig = makeHarness(installed: [])
        await rig.model.load()

        #expect(rig.model.needsDownload)
        #expect(rig.model.selection == nil)
        #expect(!rig.model.canAdvance)
    }

    @Test("with other models pulled and the recommended one missing, nothing is preselected")
    func otherPulledNoPreselection() async {
        let rig = makeHarness(installed: ["fake-other:2b"])
        await rig.model.load()

        #expect(rig.model.needsDownload)
        #expect(rig.model.selection == nil)
        #expect(!rig.model.canAdvance)

        rig.model.select(other)
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.saves == [other])
    }

    @Test("a tag the engine does not have cannot be selected")
    func cannotSelectUnpulled() async {
        let rig = makeHarness(installed: ["fake-other:2b"])
        await rig.model.load()
        rig.model.select("fake-model:1b")
        #expect(rig.model.selection == nil)
    }

    // MARK: - Download

    @Test("nothing is pulled until Download is tapped")
    func noAutomaticPull() async {
        let rig = makeHarness(installed: [])
        await rig.model.load()
        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
        #expect(rig.puller.pulled.isEmpty)
        #expect(rig.model.download == nil)
    }

    @Test("a download shows progress and finishes only on the terminal success line")
    func downloadFinishesOnSuccess() async {
        let rig = makeHarness(installed: [])
        rig.puller.script = [
            ModelPullProgress(status: "pulling abc", total: 100, completed: 25),
            ModelPullProgress(status: "success"),
        ]
        await rig.model.load()
        rig.engine.tags = [recommended]

        rig.model.startDownload()
        await settle(rig.model)

        #expect(rig.puller.pulled == [recommended])
        #expect(rig.model.download?.state == .finished)
        #expect(rig.model.selection == recommended)
        #expect(rig.model.installed == [recommended])
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("a running download reports its fraction and lets the operator move on")
    func runningDownload() async {
        let rig = makeHarness(installed: [])
        rig.puller.script = [ModelPullProgress(status: "pulling abc", total: 200, completed: 50)]
        rig.puller.parks = true
        await rig.model.load()

        rig.model.startDownload()
        for _ in 0 ..< 200 where rig.model.download?.fraction == nil {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 2_000_000)
        }

        #expect(rig.model.download?.isRunning == true)
        #expect(rig.model.download?.fraction == 0.25)
        #expect(rig.model.canAdvance)
        rig.model.cancelDownload()
    }

    @Test("a second Download tap while one runs is ignored")
    func oneDownloadAtATime() async {
        let rig = makeHarness(installed: [])
        rig.puller.parks = true
        await rig.model.load()

        rig.model.startDownload()
        rig.model.startDownload()
        await Task.yield()

        #expect(rig.puller.pulled.count == 1)
        rig.model.cancelDownload()
    }

    @Test("a failure line ends the download as failed, with its message, and blocks Continue")
    func downloadFailureLine() async {
        let rig = makeHarness(installed: [])
        rig.puller.script = [ModelPullProgress(status: "error", error: "disk full")]
        await rig.model.load()

        rig.model.startDownload()
        await settle(rig.model)

        #expect(rig.model.download?.state == .failed)
        #expect(rig.model.errorMessage?.contains("disk full") == true)
        #expect(!rig.model.canAdvance)
    }

    @Test("a stream that stops without success is a partial model, not a finished one")
    func partialStream() async {
        let rig = makeHarness(installed: [])
        rig.puller.script = [ModelPullProgress(status: "pulling abc", total: 100, completed: 90)]
        await rig.model.load()

        rig.model.startDownload()
        await settle(rig.model)

        #expect(rig.model.download?.state == .failed)
        #expect(rig.model.errorMessage?.contains("stopped before it finished") == true)
        #expect(!rig.model.canAdvance)
    }

    @Test("a thrown error ends the download as failed and Download can be tried again")
    func thrownErrorThenRetry() async {
        let rig = makeHarness(installed: [])
        rig.puller.failure = URLError(.cannotConnectToHost)
        await rig.model.load()

        rig.model.startDownload()
        await settle(rig.model)
        #expect(rig.model.download?.state == .failed)

        rig.puller.failure = nil
        rig.puller.script = [ModelPullProgress(status: "success")]
        rig.engine.tags = [recommended]
        rig.model.startDownload()
        await settle(rig.model)

        #expect(rig.puller.pulled.count == 2)
        #expect(rig.model.download?.state == .finished)
        #expect(rig.model.errorMessage == nil)
        #expect(rig.model.canAdvance)
    }

    @Test("cancelling a download puts the step back to needing one")
    func cancelDownload() async {
        let rig = makeHarness(installed: [])
        rig.puller.parks = true
        await rig.model.load()
        rig.model.startDownload()
        await Task.yield()

        rig.model.cancelDownload()
        await settle(rig.model)

        #expect(rig.model.errorMessage == nil)
        #expect(!rig.model.canAdvance)
        #expect(rig.model.needsDownload)
    }

    // MARK: - Unknown engine and no recommendation

    @Test("an unreachable engine is unknown: it does not block, and it is not 'no models'")
    func unreachableDoesNotBlock() async {
        let rig = makeHarness(installed: nil)
        await rig.model.load()

        #expect(rig.model.installed == nil)
        #expect(rig.model.isEngineUnknown)
        #expect(!rig.model.needsDownload)
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("with no recommendation it lists what is pulled and preselects nothing")
    func noRecommendation() async {
        let rig = makeHarness(recommended: nil, installed: ["fake-model:1b", "fake-other:2b"])
        await rig.model.load()

        #expect(rig.model.selection == nil)
        #expect(!rig.model.needsDownload)
        #expect(!rig.model.canAdvance)

        rig.model.select(other)
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.saves == [other])
    }

    @Test("with no recommendation and no models there is nothing to download and Continue is blocked")
    func noRecommendationNoModels() async {
        let rig = makeHarness(recommended: nil, installed: [])
        await rig.model.load()
        #expect(!rig.model.needsDownload)
        #expect(!rig.model.canAdvance)
    }

    // MARK: - Persistence

    @Test("a failed save refuses to move on and says why")
    func saveFailure() async {
        let rig = makeHarness(installed: ["fake-other:2b"])
        rig.picks.failure = FakePickError()
        await rig.model.load()
        rig.model.select(other)

        #expect(!rig.model.commit())
        #expect(rig.model.errorMessage != nil)
    }

    @Test("an unchanged pick is not rewritten")
    func unchangedPickNotRewritten() async {
        let rig = makeHarness(installed: ["fake-other:2b"], pick: "fake-other:2b")
        await rig.model.load()
        rig.model.select(other)

        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("a pick already on file is preselected when it is pulled and the recommendation is not")
    func existingPickPreselected() async {
        let rig = makeHarness(installed: ["fake-other:2b"], pick: "fake-other:2b")
        await rig.model.load()
        #expect(rig.model.selection == other)
        #expect(rig.model.canAdvance)
    }
}

@MainActor
@Suite("First-run model choice, download row")
struct ModelChoiceDismissTests {
    @Test("a failed download row can be dismissed, and Download offered again")
    func dismissFailedRow() async {
        let engine = FakeEngineModels([])
        let puller = FakePuller()
        puller.failure = URLError(.cannotConnectToHost)
        let model = ModelChoiceModel(
            recommended: "fake-model:1b", installed: { try await engine.list() },
            puller: puller, picks: FakePickStore()
        )
        await model.load()
        model.startDownload()
        for _ in 0 ..< 200 where model.download?.isRunning != false {
            try? await Task.sleep(nanoseconds: 2_000_000)
        }
        #expect(model.download?.state == .failed)

        model.dismissDownload()

        #expect(model.download == nil)
        #expect(model.errorMessage == nil)
        #expect(model.needsDownload)
    }
}
