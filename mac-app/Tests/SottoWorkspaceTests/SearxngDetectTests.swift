// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Testing

@MainActor
@Suite("Settings SearXNG detection")
struct SearxngDetectTests {
    private static let found = URL(string: "http://127.0.0.1:8888")!
    private static let notice = "Found a SearXNG at http://127.0.0.1:8888 and filled it in."

    private struct Rig {
        let model: SettingsModel
        let store: FakeSettingsStore
        let applier: FakeSettingsApplier
    }

    private func make(saved: SottoSettings = SottoSettings(), probe: FakeSearxngProbe?) -> Rig {
        let store = FakeSettingsStore(settings: saved)
        let applier = FakeSettingsApplier()
        return Rig(
            model: SettingsModel(store: store, applier: applier, searxng: probe),
            store: store,
            applier: applier
        )
    }

    @Test("a found SearXNG fills the empty saved URL, saves only that field, and reconfigures")
    func fillsAnEmptyURL() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(saved: SottoSettings(orchestratorPort: 8123), probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier

        let url = await model.detectSearxng()

        #expect(url == "http://127.0.0.1:8888")
        var expected = SottoSettings(orchestratorPort: 8123)
        expected.searxngURL = "http://127.0.0.1:8888"
        #expect(store.saved == expected)
        #expect(model.saved == expected)
        #expect(model.draft.searxngURL == "http://127.0.0.1:8888")
        #expect(applier.configurations.count == 1)
        #expect(applier.configurations.first?.searxngURL == "http://127.0.0.1:8888")
        #expect(model.searxngNotice == Self.notice)
        #expect(probe.calls == 1)
    }

    @Test("a trailing slash on the found URL is not stored")
    func dropsATrailingSlash() async {
        let probe = FakeSearxngProbe(result: URL(string: "http://127.0.0.1:8888/"))
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier

        _ = await model.detectSearxng()

        #expect(store.saved?.searxngURL == "http://127.0.0.1:8888")
    }

    @Test("a saved URL is never overwritten and the probe never runs")
    func keepsASavedURL() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(saved: SottoSettings(searxngURL: "http://search.local:9000"), probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier

        let url = await model.detectSearxng()

        #expect(url == "http://search.local:9000")
        #expect(probe.calls == 0)
        #expect(store.saved == nil)
        #expect(applier.configurations.isEmpty)
        #expect(model.searxngNotice == nil)
    }

    @Test("a typed draft URL stops detection before the probe")
    func skipsWhenTheDraftHasAURL() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier
        model.draft.searxngURL = "http://typed.local:1"

        let url = await model.detectSearxng()

        #expect(url == nil)
        #expect(probe.calls == 0)
        #expect(store.saved == nil)
        #expect(applier.configurations.isEmpty)
        #expect(model.draft.searxngURL == "http://typed.local:1")
    }

    @Test("a failed probe changes nothing")
    func failedProbeChangesNothing() async {
        let probe = FakeSearxngProbe(result: nil)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier

        let url = await model.detectSearxng()

        #expect(url == nil)
        #expect(probe.calls == 1)
        #expect(store.saved == nil)
        #expect(applier.configurations.isEmpty)
        #expect(model.searxngNotice == nil)
    }

    @Test("a half-typed port elsewhere in the draft is neither saved nor touched")
    func leavesOtherDraftFieldsAlone() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier
        model.draft.orchestratorPort = 8123

        _ = await model.detectSearxng()

        #expect(model.draft.orchestratorPort == 8123)
        #expect(store.saved?.orchestratorPort == SottoSettings().orchestratorPort)
        #expect(model.isDirty)
    }

    @Test("a second call while one probe runs does not probe again")
    func doesNotProbeConcurrently() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier
        let inner = InnerResult()
        probe.onDetect = {
            await inner.set(model.detectSearxng())
        }

        _ = await model.detectSearxng()

        #expect(probe.calls == 1)
        #expect(await inner.value == nil)
    }

    @Test("a URL saved while the probe runs is kept and nothing else is written")
    func savedDuringProbeWins() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier
        probe.onDetect = {
            model.draft.searxngURL = "http://mine.local:5"
            await model.save()
        }

        let url = await model.detectSearxng()

        #expect(url == "http://mine.local:5")
        #expect(store.saved?.searxngURL == "http://mine.local:5")
        #expect(applier.configurations.count == 1)
        #expect(model.searxngNotice == nil)
    }

    @Test("no probe seam means nil")
    func noSeam() async {
        let rig = make(probe: nil)
        let model = rig.model, store = rig.store, applier = rig.applier

        #expect(await model.detectSearxng() == nil)
        #expect(store.saved == nil)
    }

    @Test("the note clears when the user saves a different URL, and survives an unrelated save")
    func noticeLifecycle() async {
        let probe = FakeSearxngProbe(result: Self.found)
        let rig = make(probe: probe)
        let model = rig.model, store = rig.store, applier = rig.applier
        _ = await model.detectSearxng()

        model.draft.orchestratorPort = 8123
        await model.save()
        #expect(model.searxngNotice == Self.notice)

        model.draft.searxngURL = "http://mine.local:5"
        await model.save()
        #expect(model.searxngNotice == nil)
    }
}

private actor InnerResult {
    private(set) var value: String?
    func set(_ new: String?) {
        value = new
    }
}
