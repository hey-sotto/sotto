// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

final class LogLineAssemblerTests: XCTestCase {
    func testSplitsCompleteLinesAndHoldsThePartialTail() {
        var assembler = LogLineAssembler()
        let lines = assembler.consume(Data("first\nsecond\nthi".utf8))
        XCTAssertEqual(lines, ["first", "second"])
        XCTAssertEqual(assembler.flush(), ["thi"])
    }

    func testJoinsALineSplitAcrossChunks() {
        var assembler = LogLineAssembler()
        XCTAssertEqual(assembler.consume(Data("hel".utf8)), [])
        XCTAssertEqual(assembler.consume(Data("lo world\n".utf8)), ["hello world"])
        XCTAssertEqual(assembler.flush(), [])
    }

    func testStripsTheCarriageReturnOfCRLFOutput() {
        var assembler = LogLineAssembler()
        XCTAssertEqual(assembler.consume(Data("windows\r\nunix\n".utf8)), ["windows", "unix"])
    }

    func testKeepsBlankLines() {
        var assembler = LogLineAssembler()
        XCTAssertEqual(assembler.consume(Data("a\n\nb\n".utf8)), ["a", "", "b"])
    }

    func testFlushYieldsTheHeldTailOnlyOnce() {
        var assembler = LogLineAssembler()
        _ = assembler.consume(Data("tail".utf8))
        XCTAssertEqual(assembler.flush(), ["tail"])
        XCTAssertEqual(assembler.flush(), [])
    }

    func testReleasesAnOverlongLineRatherThanBufferingForever() {
        // A service that draws a progress bar with carriage returns and no newline would
        // otherwise buffer its whole run in memory and show nothing until it exited.
        var assembler = LogLineAssembler(maximumPendingBytes: 8)
        XCTAssertEqual(assembler.consume(Data("0123456789".utf8)), ["0123456789"])
        XCTAssertEqual(assembler.flush(), [])
        XCTAssertEqual(assembler.consume(Data("rest\n".utf8)), ["rest"])
    }
}

final class ServiceLogStoreTests: XCTestCase {
    /// A clock that hands out one fixed instant per call, so timestamps are assertable.
    private func steppingClock(from start: Double) -> @Sendable () -> Date {
        let counter = Counter()
        return { Date(timeIntervalSince1970: start + Double(counter.next())) }
    }

    func testAppendStampsAnIncreasingSequenceAndATimestamp() {
        let store = ServiceLogStore(now: steppingClock(from: 1_700_000_000))
        store.append(service: .orchestrator, stream: .stdout, text: "one")
        store.append(service: .orchestrator, stream: .stderr, text: "two")

        let lines = store.lines(for: .orchestrator)
        XCTAssertEqual(lines.map(\.text), ["one", "two"])
        XCTAssertEqual(lines.map(\.stream), [.stdout, .stderr])
        XCTAssertEqual(lines.map(\.id), [0, 1])
        XCTAssertEqual(lines.map(\.timestamp.timeIntervalSince1970), [1_700_000_000, 1_700_000_001])
    }

    func testKeepsOnlyTheMostRecentLinesUpToCapacity() {
        let store = ServiceLogStore(capacity: 3)
        for index in 0 ..< 5 {
            store.append(service: .ollama, stream: .stdout, text: "line \(index)")
        }
        XCTAssertEqual(store.lines(for: .ollama).map(\.text), ["line 2", "line 3", "line 4"])
    }

    func testLinesAreIsolatedPerService() {
        let store = ServiceLogStore()
        store.append(service: .ollama, stream: .stdout, text: "engine")
        store.append(service: .sidecar, stream: .stdout, text: "transport")

        XCTAssertEqual(store.lines(for: .ollama).map(\.text), ["engine"])
        XCTAssertEqual(store.lines(for: .sidecar).map(\.text), ["transport"])
        XCTAssertTrue(store.lines(for: .kokoro).isEmpty)
    }

    func testClearEmptiesOnlyTheNamedService() {
        let store = ServiceLogStore()
        store.append(service: .ollama, stream: .stdout, text: "engine")
        store.append(service: .sidecar, stream: .stdout, text: "transport")

        store.clear(.ollama)

        XCTAssertTrue(store.lines(for: .ollama).isEmpty)
        XCTAssertEqual(store.lines(for: .sidecar).map(\.text), ["transport"])
    }

    func testExportTextRendersTimestampStreamAndText() {
        let store = ServiceLogStore(now: steppingClock(from: 1_700_000_000.25))
        store.append(service: .orchestrator, stream: .stdout, text: "listening on 8000")
        store.append(service: .orchestrator, stream: .stderr, text: "peer rejected")

        XCTAssertEqual(
            store.exportText(for: .orchestrator),
            """
            2023-11-14T22:13:20.250Z [stdout] listening on 8000
            2023-11-14T22:13:21.250Z [stderr] peer rejected

            """
        )
    }

    func testExportOfAServiceWithNoOutputIsEmpty() {
        XCTAssertEqual(ServiceLogStore().exportText(for: .kokoro), "")
    }

    func testEveryLineIsWrittenThroughToTheWriter() {
        let writer = RecordingLogWriter()
        let store = ServiceLogStore(writer: writer, now: steppingClock(from: 1_700_000_000.25))
        store.append(service: .sidecar, stream: .stderr, text: "no route")

        XCTAssertEqual(writer.written.map(\.service), [.sidecar])
        XCTAssertEqual(writer.written.map(\.text), ["2023-11-14T22:13:20.250Z [stderr] no route"])
    }

    func testThePersistedOrderMatchesTheBufferedOrderUnderConcurrentAppends() {
        // The two streams of one child are read on separate queues, and the file is the
        // record an operator reasons about causally. Handing the writer a line whose
        // sequence number was assigned earlier than another's, but after it, would put
        // the effect above the cause in the file.
        let writer = RecordingLogWriter()
        let store = ServiceLogStore(capacity: 4000, writer: writer)
        let group = DispatchGroup()
        for stream in [ServiceLogStream.stdout, .stderr] {
            DispatchQueue.global().async(group: group) {
                for index in 0 ..< 500 {
                    store.append(service: .orchestrator, stream: stream, text: "\(index)")
                }
            }
        }
        group.wait()

        let buffered = store.lines(for: .orchestrator).map(ServiceLogStore.format)
        XCTAssertEqual(buffered.count, 1000)
        XCTAssertEqual(writer.written.map(\.text), buffered)
    }

    func testClearingDoesNotTouchThePersistedFile() {
        // The on-disk log is the durable record an operator attaches to a bug report;
        // emptying the viewer's buffer must not delete it behind their back.
        let writer = RecordingLogWriter()
        let store = ServiceLogStore(writer: writer)
        store.append(service: .sidecar, stream: .stdout, text: "up")
        store.clear(.sidecar)

        XCTAssertEqual(writer.written.count, 1)
    }
}

final class RotatingFileLogWriterTests: XCTestCase {
    private var directory: URL!

    override func setUpWithError() throws {
        directory = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("sotto-logs-\(UUID().uuidString)", isDirectory: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: directory)
    }

    func testCreatesThePerServiceFileAndAppendsLines() throws {
        let writer = RotatingFileLogWriter(directory: directory)
        writer.write("first", for: .orchestrator)
        writer.write("second", for: .orchestrator)

        let contents = try String(contentsOf: writer.fileURL(for: .orchestrator), encoding: .utf8)
        XCTAssertEqual(contents, "first\nsecond\n")
    }

    func testRotatesOnceTheFileExceedsTheByteLimit() throws {
        let writer = RotatingFileLogWriter(directory: directory, byteLimit: 16)
        writer.write("0123456789abcdef", for: .ollama)
        writer.write("after rotation", for: .ollama)

        let current = try String(contentsOf: writer.fileURL(for: .ollama), encoding: .utf8)
        let previous = try String(contentsOf: writer.previousFileURL(for: .ollama), encoding: .utf8)
        XCTAssertEqual(current, "after rotation\n")
        XCTAssertEqual(previous, "0123456789abcdef\n")
    }

    func testRotationKeepsExactlyOnePreviousGeneration() throws {
        let writer = RotatingFileLogWriter(directory: directory, byteLimit: 4)
        for index in 0 ..< 4 {
            writer.write("gen \(index)", for: .ollama)
        }

        let current = try String(contentsOf: writer.fileURL(for: .ollama), encoding: .utf8)
        let previous = try String(contentsOf: writer.previousFileURL(for: .ollama), encoding: .utf8)
        XCTAssertEqual(current, "gen 3\n")
        XCTAssertEqual(previous, "gen 2\n")

        let files = try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted()
        XCTAssertEqual(files, ["ollama.1.log", "ollama.log"])
    }

    func testARelaunchAppendsToTheExistingFileRatherThanTruncatingIt() throws {
        // Each writer here stands for one run of the app. Truncating would throw away the
        // log of the run that just crashed, which is the one worth reading.
        RotatingFileLogWriter(directory: directory).write("first run", for: .orchestrator)
        let second = RotatingFileLogWriter(directory: directory)
        second.write("second run", for: .orchestrator)

        XCTAssertEqual(
            try String(contentsOf: second.fileURL(for: .orchestrator), encoding: .utf8),
            "first run\nsecond run\n"
        )
    }

    func testARelaunchRotatesAFileTheLastRunLeftOversized() throws {
        RotatingFileLogWriter(directory: directory, byteLimit: 1 << 20)
            .write("0123456789abcdef", for: .ollama)
        let second = RotatingFileLogWriter(directory: directory, byteLimit: 8)
        second.write("fresh", for: .ollama)

        XCTAssertEqual(
            try String(contentsOf: second.fileURL(for: .ollama), encoding: .utf8), "fresh\n"
        )
        XCTAssertEqual(
            try String(contentsOf: second.previousFileURL(for: .ollama), encoding: .utf8),
            "0123456789abcdef\n"
        )
    }

    func testServicesGetSeparateFiles() throws {
        let writer = RotatingFileLogWriter(directory: directory)
        writer.write("engine", for: .ollama)
        writer.write("transport", for: .sidecar)

        XCTAssertEqual(
            try String(contentsOf: writer.fileURL(for: .ollama), encoding: .utf8), "engine\n"
        )
        XCTAssertEqual(
            try String(contentsOf: writer.fileURL(for: .sidecar), encoding: .utf8), "transport\n"
        )
    }
}

// MARK: - Doubles

private final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var value = 0

    func next() -> Int {
        lock.lock()
        defer { lock.unlock() }
        defer { value += 1 }
        return value
    }
}

private final class RecordingLogWriter: ServiceLogWriter, @unchecked Sendable {
    struct Entry: Equatable {
        let service: ManagedService
        let text: String
    }

    private let lock = NSLock()
    private var entries: [Entry] = []

    var written: [Entry] {
        lock.lock()
        defer { lock.unlock() }
        return entries
    }

    func write(_ line: String, for service: ManagedService) {
        lock.lock()
        defer { lock.unlock() }
        entries.append(Entry(service: service, text: line))
    }
}
