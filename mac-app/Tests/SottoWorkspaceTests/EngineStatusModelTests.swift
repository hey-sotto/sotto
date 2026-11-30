// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import Testing

private actor Recorder {
    private(set) var sources: [EngineChecker.Source] = []
    func record(_ source: EngineChecker.Source) {
        sources.append(source)
    }
}

@MainActor
@Suite("Engine status model")
struct EngineStatusModelTests {
    private let differs = EngineStatus.differs(
        running: EngineVersion(text: "9.9.0"), pinned: EngineVersion(text: "9.9.9")
    )

    @Test("it starts with nothing to say")
    func initial() {
        let model = EngineStatusModel { _ in .matches }
        #expect(model.status == nil)
    }

    @Test("an adopted engine is read over HTTP, a launched one by binary")
    func chooseSource() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return .matches
        }
        await model.refresh(isExternal: true, isUp: true)
        await model.refresh(isExternal: false, isUp: true)
        #expect(await recorder.sources == [.adopted, .launched])
    }

    @Test("an unchanged situation is not re-read on every monitor tick")
    func cachesUntilChange() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return differs
        }
        await model.refresh(isExternal: true, isUp: true)
        await model.refresh(isExternal: true, isUp: true)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources.count == 1)
        #expect(model.status == differs)

        await model.refresh(isExternal: false, isUp: true)
        #expect(await recorder.sources.count == 2)
    }

    @Test("an adopted engine that is not up yet is read once it is")
    func waitsForEngine() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return .matches
        }
        await model.refresh(isExternal: true, isUp: false)
        #expect(await recorder.sources.isEmpty)
        #expect(model.status == nil)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources == [.adopted])
    }
}
