// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import Testing

@Suite("Service logs model")
@MainActor
struct ServiceLogsModelTests {
    @Test("showing a service loads that service's captured lines")
    func showLoadsLines() {
        let source = FakeLogSource()
        source.append(.orchestrator, "listening on 8000")
        source.append(.ollama, "loaded gemma4")
        let model = ServiceLogsModel(source: source)

        model.show(serviceID: "orchestrator")

        #expect(model.serviceID == "orchestrator")
        #expect(model.lines.map(\.text) == ["listening on 8000"])
    }

    @Test("showing nothing empties the viewer")
    func showNilClears() {
        let source = FakeLogSource()
        source.append(.orchestrator, "up")
        let model = ServiceLogsModel(source: source)
        model.show(serviceID: "orchestrator")

        model.show(serviceID: nil)

        #expect(model.serviceID == nil)
        #expect(model.lines.isEmpty)
    }

    @Test("an id that names no managed service reads nothing")
    func unknownServiceIsInert() {
        let source = FakeLogSource()
        source.append(.orchestrator, "up")
        let model = ServiceLogsModel(source: source)

        model.show(serviceID: "not-a-service")

        #expect(model.lines.isEmpty)
        #expect(source.readCount == 0)
    }

    @Test("refresh picks up lines captured since the last read")
    func refreshSeesNewLines() {
        let source = FakeLogSource()
        source.append(.sidecar, "listening")
        let model = ServiceLogsModel(source: source)
        model.show(serviceID: "sidecar")

        source.append(.sidecar, "peer dialed")
        model.refresh()

        #expect(model.lines.map(\.text) == ["listening", "peer dialed"])
    }

    @Test("clearing empties the shown service in the store and in the viewer")
    func clearEmptiesBoth() {
        let source = FakeLogSource()
        source.append(.sidecar, "listening")
        source.append(.ollama, "loaded gemma4")
        let model = ServiceLogsModel(source: source)
        model.show(serviceID: "sidecar")

        model.clear()

        #expect(model.lines.isEmpty)
        #expect(source.lines(for: .sidecar).isEmpty)
        #expect(source.lines(for: .ollama).count == 1)
    }

    @Test("clearing with nothing shown touches no service")
    func clearWithNoSelectionIsInert() {
        let source = FakeLogSource()
        source.append(.sidecar, "listening")
        let model = ServiceLogsModel(source: source)

        model.clear()

        #expect(source.lines(for: .sidecar).count == 1)
    }

    @Test("export renders the shown service's log as text")
    func exportRendersText() {
        let source = FakeLogSource()
        source.append(.orchestrator, "listening on 8000")
        let model = ServiceLogsModel(source: source)
        model.show(serviceID: "orchestrator")

        #expect(model.exportText().contains("listening on 8000"))
        #expect(model.exportFilename == "sotto-orchestrator.log")
    }

    @Test("export with nothing shown is empty and generically named")
    func exportWithNoSelection() {
        let model = ServiceLogsModel(source: FakeLogSource())

        #expect(model.exportText().isEmpty)
        #expect(model.exportFilename == "sotto.log")
    }

    @Test("following keeps the viewer current without an explicit refresh")
    func followingPolls() async throws {
        let source = FakeLogSource()
        let model = ServiceLogsModel(source: source, pollInterval: .milliseconds(10))
        model.show(serviceID: "ollama")
        model.startFollowing()
        defer { model.stopFollowing() }

        source.append(.ollama, "loaded gemma4")

        try await waitUntil { model.lines.map(\.text) == ["loaded gemma4"] }
    }

    @Test("following stops when it is told to")
    func stopFollowingStopsPolling() async throws {
        let source = FakeLogSource()
        let model = ServiceLogsModel(source: source, pollInterval: .milliseconds(10))
        model.show(serviceID: "ollama")
        model.startFollowing()
        source.append(.ollama, "first")
        try await waitUntil { model.lines.count == 1 }

        model.stopFollowing()
        source.append(.ollama, "second")
        try await Task.sleep(for: .milliseconds(120))

        #expect(model.lines.map(\.text) == ["first"])
    }

    /// Polls a condition until it holds, or fails the test on timeout.
    ///
    /// The follow loop is a timer, so there is nothing to await; a bounded poll is the
    /// honest way to join that boundary.
    private func waitUntil(
        _ condition: () -> Bool,
        timeout: Duration = .seconds(2),
        sourceLocation: SourceLocation = #_sourceLocation
    ) async throws {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while ContinuousClock.now < deadline {
            if condition() {
                return
            }
            try await Task.sleep(for: .milliseconds(5))
        }
        Issue.record("timed out waiting for the follow loop", sourceLocation: sourceLocation)
    }
}

/// An in-memory `ServiceLogReading` the model can be driven against.
private final class FakeLogSource: ServiceLogReading, @unchecked Sendable {
    private let lock = NSLock()
    private var buffers: [ManagedService: [ServiceLogLine]] = [:]
    private var reads = 0
    private var sequence = 0

    /// How many times the model asked for a service's lines.
    var readCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return reads
    }

    func append(_ service: ManagedService, _ text: String) {
        lock.lock()
        defer { lock.unlock() }
        let line = ServiceLogLine(
            id: sequence,
            service: service,
            stream: .stdout,
            timestamp: Date(timeIntervalSince1970: 1_700_000_000 + Double(sequence)),
            text: text
        )
        sequence += 1
        buffers[service, default: []].append(line)
    }

    func lines(for service: ManagedService) -> [ServiceLogLine] {
        lock.lock()
        defer { lock.unlock() }
        reads += 1
        return buffers[service] ?? []
    }

    func clear(_ service: ManagedService) {
        lock.lock()
        defer { lock.unlock() }
        buffers[service] = []
    }

    func exportText(for service: ManagedService) -> String {
        lines(for: service).map { "\($0.text)" }.joined(separator: "\n")
    }
}
