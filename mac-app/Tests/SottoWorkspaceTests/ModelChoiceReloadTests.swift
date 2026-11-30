// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("First-run model choice, reloads and notes")
struct ModelChoiceReloadTests {
    private let recommended = "fake-model:1b"
    private let other = "fake-other:2b"

    private struct Harness {
        let model: ModelChoiceModel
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
            recommended: recommended, installed: { try await engine.list() },
            puller: puller, picks: picks, brainIsRunning: { brainRunning }
        )
        return Harness(model: model, puller: puller, picks: picks)
    }

    @Test("a reload during a download keeps the download as the choice, even over a pick on file")
    func reloadDuringDownloadKeepsChoice() async {
        let rig = makeHarness(installed: [other], pick: other)
        rig.puller.parks = true
        await rig.model.load()
        rig.model.startDownload()
        #expect(rig.model.selection == recommended)

        await rig.model.load()

        #expect(rig.model.selection == recommended)
        #expect(rig.model.download?.isRunning == true)
        #expect(rig.model.commit())
        // Choosing the recommended model clears the other pick, so the brain does not start on it.
        #expect(rig.picks.pick == nil)
    }

    @Test("a reload during a download never falls back to a pick that is no longer pulled")
    func reloadDuringDownloadStalePick() async {
        let rig = makeHarness(installed: [], pick: "fake-gone:9b")
        rig.puller.parks = true
        await rig.model.load()
        rig.model.startDownload()

        await rig.model.load()

        #expect(rig.model.selection == recommended)
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.pick == nil)
    }

    @Test("another pulled model chosen during a download stays chosen across a reload")
    func reloadKeepsPulledChoiceMadeDuringDownload() async {
        let rig = makeHarness(installed: [other])
        rig.puller.parks = true
        await rig.model.load()
        rig.model.startDownload()
        rig.model.select(other)

        await rig.model.load()

        #expect(rig.model.selection == other)
    }

    @Test("a slow read that lands after a newer one is dropped")
    func staleReadDropped() async {
        let gate = GatedEngineModels()
        let model = ModelChoiceModel(
            recommended: recommended, installed: { try await gate.list() },
            puller: FakePuller(), picks: FakePickStore()
        )
        let first = Task { await model.load() }
        while gate.pending < 1 {
            await Task.yield()
        }
        let second = Task { await model.load() }
        while gate.pending < 2 {
            await Task.yield()
        }
        // The newer read answers first; the older one then fails late.
        gate.release(at: 1, [recommended])
        await second.value
        #expect(model.installed == [recommended])

        gate.release(at: 0, nil)
        await first.value

        #expect(model.installed == [recommended])
        #expect(!model.isEngineUnknown)
    }

    @Test("a bare recommended name matches its :latest listing")
    func bareNameMatchesLatest() async {
        let rig = makeHarness(recommended: "fake-bare", installed: ["fake-bare:latest"])
        await rig.model.load()

        #expect(rig.model.recommendedIsPulled)
        #expect(rig.model.selection == "fake-bare:latest")
        #expect(rig.model.canAdvance)
        #expect(rig.model.commit())
        #expect(rig.picks.saves.isEmpty)
    }

    @Test("a running brain is noted, so a pick is not claimed to be live")
    func brainRunningNoted() async {
        let running = makeHarness(brainRunning: true)
        await running.model.load()
        #expect(running.model.brainIsRunning)

        let idle = makeHarness(brainRunning: false)
        await idle.model.load()
        #expect(!idle.model.brainIsRunning)
    }

    @Test("a blocked Continue says why, and an open one says nothing")
    func continueHint() async {
        let blocked = makeHarness(installed: [])
        await blocked.model.load()
        #expect(blocked.model.continueHint != nil)

        let open = makeHarness()
        await open.model.load()
        #expect(open.model.continueHint == nil)

        let unknown = makeHarness(installed: nil)
        await unknown.model.load()
        #expect(unknown.model.continueHint == nil)
    }

    @Test("with no recommendation and nothing pulled, the hint says how to get a model")
    func emptyDevBuildHint() async {
        let rig = makeHarness(recommended: nil, installed: [])
        await rig.model.load()
        #expect(rig.model.continueHint?.contains("Check again") == true)
    }

    private func settleDownload(_ model: ModelChoiceModel) async {
        for _ in 0 ..< 200 where model.download?.isRunning != false {
            await Task.yield()
            try? await Task.sleep(nanoseconds: 2_000_000)
        }
    }

    @Test("an engine refusal shows the engine's own words, not a type name")
    func engineRefusalShowsItsText() async {
        let rig = makeHarness(installed: [])
        rig.puller.failure = EnginePullError(message: "pull model manifest: file does not exist")
        await rig.model.load()

        rig.model.startDownload()
        await settleDownload(rig.model)

        #expect(rig.model.errorMessage == "pull model manifest: file does not exist")
    }

    @Test("stopping a download records which one, so the step can say so aloud")
    func stopRecordsTag() async {
        let rig = makeHarness(installed: [])
        rig.puller.parks = true
        await rig.model.load()
        rig.model.startDownload()
        await Task.yield()
        #expect(rig.model.stoppedTag == nil)

        rig.model.cancelDownload()
        await settleDownload(rig.model)

        #expect(rig.model.stoppedTag == recommended)
        rig.puller.parks = false
        rig.puller.script = [ModelPullProgress(status: "success")]
        rig.model.startDownload()
        #expect(rig.model.stoppedTag == nil)
    }
}
