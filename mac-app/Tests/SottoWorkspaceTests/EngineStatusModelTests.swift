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

private final class Clock: @unchecked Sendable {
    var now = Date(timeIntervalSince1970: 1_000_000)
    func advance(_ seconds: TimeInterval) {
        now = now.addingTimeInterval(seconds)
    }
}

/// Holds a check open until the test lets it finish, to stage an older read finishing last.
private actor Gate {
    private var continuation: CheckedContinuation<Void, Never>?
    private(set) var arrived = false
    func wait() async {
        arrived = true
        await withCheckedContinuation { continuation = $0 }
    }

    func release() {
        continuation?.resume()
        continuation = nil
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

    private let installed = EngineStatus.absent(pinned: EngineVersion(text: "9.9.9"))

    @Test("an absent engine is read again once it is installed and up")
    func absentThenInstalled() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            let count = await recorder.sources.count
            await recorder.record(source)
            return count == 0 ? installed : .matches
        }
        await model.refresh(isExternal: false, isUp: false)
        #expect(model.status == installed)
        await model.refresh(isExternal: false, isUp: true)
        #expect(model.status == .matches)
    }

    @Test("a stop then a start re-reads the engine")
    func stopStart() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return .matches
        }
        await model.refresh(isExternal: false, isUp: true)
        await model.refresh(isExternal: false, isUp: true)
        #expect(await recorder.sources.count == 1)
        await model.refresh(isExternal: false, isUp: false)
        await model.refresh(isExternal: false, isUp: true)
        #expect(await recorder.sources.count == 2)
    }

    @Test("an adopted engine restarted between two reads is read again")
    func adoptedRestart() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return .matches
        }
        await model.refresh(isExternal: true, isUp: true)
        await model.refresh(isExternal: true, isUp: false)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources == [.adopted, .adopted])
    }

    @Test("an unreadable engine is retried on a slow cadence, not remembered")
    func unknownRetried() async {
        let recorder = Recorder()
        let clock = Clock()
        let model = EngineStatusModel(retryInterval: 60, now: { clock.now }, check: { source in
            let count = await recorder.sources.count
            await recorder.record(source)
            return count == 0 ? .unknown : .matches
        })
        await model.refresh(isExternal: true, isUp: true)
        #expect(model.status == .unknown)
        clock.advance(30)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources.count == 1)
        clock.advance(31)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources.count == 2)
        #expect(model.status == .matches)
        clock.advance(600)
        await model.refresh(isExternal: true, isUp: true)
        #expect(await recorder.sources.count == 2)
    }

    @Test("an older read finishing last does not overwrite the newer one")
    func staleResultDropped() async {
        let gate = Gate()
        let model = EngineStatusModel { source in
            if source == .adopted {
                await gate.wait()
                return .unknown
            }
            return .matches
        }
        let first = Task { await model.refresh(isExternal: true, isUp: true) }
        while await !gate.arrived {
            await Task.yield()
        }
        await model.refresh(isExternal: false, isUp: true)
        #expect(model.status == .matches)
        await gate.release()
        await first.value
        #expect(model.status == .matches)
    }

    @Test("a read in flight is dropped when the engine switches to an adopted one that is not up")
    func staleResultDroppedOnAdoptedNotUp() async {
        let gate = Gate()
        let model = EngineStatusModel { _ in
            await gate.wait()
            return .unknown
        }
        let first = Task { await model.refresh(isExternal: false, isUp: true) }
        while await !gate.arrived {
            await Task.yield()
        }
        await model.refresh(isExternal: true, isUp: false)
        await gate.release()
        await first.value
        #expect(model.status == nil)
    }

    @Test("the supervisor snapshot decides the source and whether the engine is up")
    func snapshotMapping() async {
        let recorder = Recorder()
        let model = EngineStatusModel { source in
            await recorder.record(source)
            return .matches
        }
        await model.refresh(states: [.ollama: .stopped], adopted: [.ollama])
        #expect(await recorder.sources.isEmpty)
        await model.refresh(states: [.ollama: .running], adopted: [.ollama])
        #expect(await recorder.sources == [.adopted])
        await model.refresh(states: [.ollama: .running], adopted: [])
        #expect(await recorder.sources == [.adopted, .launched])
    }
}
