// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

final class ProcessServiceRunnerLogCaptureTests: XCTestCase {
    func testCapturesChildStdoutAndStderr() async throws {
        let sink = RecordingLogSink()
        let runner = ProcessServiceRunner(logSink: sink)
        let spec = ServiceSpec(
            service: .orchestrator,
            executable: "/bin/sh",
            arguments: ["-c", "echo hello; echo boom 1>&2"]
        )

        let process = try runner.launch(spec)
        try await sink.waitForLines(count: 2, timeout: .seconds(5))
        process.terminate()

        let captured = sink.captured
        XCTAssertEqual(captured.count, 2)
        XCTAssertTrue(captured.contains { $0.stream == .stdout && $0.text == "hello" })
        XCTAssertTrue(captured.contains { $0.stream == .stderr && $0.text == "boom" })
        XCTAssertTrue(captured.allSatisfy { $0.service == .orchestrator })
    }

    func testCapturesAFinalLineWithNoTrailingNewline() async throws {
        let sink = RecordingLogSink()
        let runner = ProcessServiceRunner(logSink: sink)
        let spec = ServiceSpec(
            service: .sidecar,
            executable: "/bin/sh",
            arguments: ["-c", "printf 'no newline'"]
        )

        let process = try runner.launch(spec)
        try await sink.waitForLines(count: 1, timeout: .seconds(5))
        process.terminate()

        XCTAssertEqual(sink.captured.map(\.text), ["no newline"])
    }

    func testALastGaspSurvivesTerminationAndTheHandleBeingDropped() async throws {
        // What `Supervisor.stop()` does: terminate, then drop the handle. The dying
        // words of a service are the whole reason to capture its output, so the capture
        // has to outlive the handle rather than being torn down with it.
        let sink = RecordingLogSink()
        let runner = ProcessServiceRunner(logSink: sink)
        let spec = ServiceSpec(
            service: .orchestrator,
            executable: "/bin/sh",
            arguments: ["-c", "printf 'panic: last words'; sleep 30"]
        )

        var process: RunningService? = try runner.launch(spec)
        try await Task.sleep(for: .milliseconds(200))
        process?.terminate()
        process = nil

        try await sink.waitForLines(count: 1, timeout: .seconds(5))
        XCTAssertEqual(sink.captured.map(\.text), ["panic: last words"])
    }

    func testRepeatedLaunchesDoNotLeakFileDescriptors() async throws {
        // A crashed service is relaunched by every monitor tick. Two pipes per launch
        // that are never closed would walk a long-running supervisor into EMFILE.
        let sink = RecordingLogSink()
        let runner = ProcessServiceRunner(logSink: sink)
        let spec = ServiceSpec(
            service: .ollama,
            executable: "/bin/sh",
            arguments: ["-c", "echo tick"]
        )

        // One warm-up launch first: the very first spawn allocates descriptors that are
        // Foundation's, not ours, and counting from before it would read as a leak.
        var warmUp: RunningService? = try runner.launch(spec)
        try await sink.waitForLines(count: 1, timeout: .seconds(5))
        warmUp?.terminate()
        warmUp = nil
        try await Task.sleep(for: .milliseconds(200))

        let baseline = openFileDescriptorCount()
        for index in 1 ... 8 {
            var process: RunningService? = try runner.launch(spec)
            try await sink.waitForLines(count: 1 + index, timeout: .seconds(5))
            process?.terminate()
            process = nil
        }

        try await waitUntil(timeout: .seconds(3)) { openFileDescriptorCount() <= baseline + 4 }
        XCTAssertLessThanOrEqual(openFileDescriptorCount(), baseline + 4)
    }

    /// How many of the low file descriptors this process currently holds open.
    private func openFileDescriptorCount() -> Int {
        (0 ..< 512).reduce(0) { count, descriptor in
            fcntl(descriptor, F_GETFD) == -1 ? count : count + 1
        }
    }

    /// Polls a condition until it holds or the timeout expires. Never fails on its own;
    /// the caller asserts afterwards so the failure message names the real expectation.
    private func waitUntil(timeout: Duration, _ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while ContinuousClock.now < deadline, !condition() {
            try await Task.sleep(for: .milliseconds(25))
        }
    }
}

// MARK: - Doubles

private final class RecordingLogSink: ServiceLogSink, @unchecked Sendable {
    struct Entry {
        let service: ManagedService
        let stream: ServiceLogStream
        let text: String
    }

    private let lock = NSLock()
    private var entries: [Entry] = []

    var captured: [Entry] {
        lock.lock()
        defer { lock.unlock() }
        return entries
    }

    func append(service: ManagedService, stream: ServiceLogStream, text: String) {
        lock.lock()
        defer { lock.unlock() }
        entries.append(Entry(service: service, stream: stream, text: text))
    }

    /// Polls until at least `count` lines have arrived, or fails the wait.
    ///
    /// Pipe reads land on Dispatch's own queues, so there is no completion to await; a
    /// bounded poll is the honest way to join that boundary from a test.
    func waitForLines(count: Int, timeout: Duration) async throws {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while ContinuousClock.now < deadline {
            if captured.count >= count {
                return
            }
            try await Task.sleep(for: .milliseconds(20))
        }
        XCTFail("timed out waiting for \(count) captured log lines, saw \(captured.count)")
    }
}
