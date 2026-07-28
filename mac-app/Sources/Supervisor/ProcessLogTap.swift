// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Pipes one child process's stdout and stderr into a `ServiceLogSink`, a whole line at
/// a time.
///
/// Each stream gets its own pipe and its own line assembler, so a partial write on one
/// never corrupts the other and stderr stays distinguishable from stdout. Reads arrive on
/// Dispatch's own queues, one per pipe, which is why the assembler state is behind a
/// lock: two streams of the same child can be read concurrently.
///
/// EOF is the teardown signal, and the only one. When the child exits and closes its end,
/// the read handler sees an empty chunk, releases any final line that had no trailing
/// newline (a crash message, most often), removes itself, and closes the descriptor. That
/// is why the tap is not tied to the lifetime of the `RunningService` handle: see `read`.
final class ProcessLogTap: @unchecked Sendable {
    private let service: ManagedService
    private let sink: ServiceLogSink
    private let lock = NSLock()

    private var assemblers: [ServiceLogStream: LogLineAssembler] = [
        .stdout: LogLineAssembler(),
        .stderr: LogLineAssembler(),
    ]
    private var pipes: [ServiceLogStream: Pipe] = [:]

    /// Creates a tap for one service's process.
    ///
    /// - Parameters:
    ///   - service: The service whose output this captures.
    ///   - sink: Where captured lines go.
    init(service: ManagedService, sink: ServiceLogSink) {
        self.service = service
        self.sink = sink
    }

    /// Attaches fresh pipes to a process's stdout and stderr. Call before `run()`.
    ///
    /// - Parameter process: The not-yet-launched process.
    func attach(to process: Process) {
        let out = Pipe()
        let err = Pipe()
        process.standardOutput = out
        process.standardError = err
        lock.lock()
        pipes = [.stdout: out, .stderr: err]
        lock.unlock()
        read(out, as: .stdout)
        read(err, as: .stderr)
    }

    /// Removes both read handlers, releases any held partial lines, and closes the read
    /// ends. Used when a launch failed, so nothing will ever reach EOF on its own.
    func detach() {
        for stream in ServiceLogStream.allCases {
            close(stream)
        }
    }

    // MARK: - Internals

    /// Installs the read handler for one stream.
    ///
    /// The closure captures the tap **strongly**, which is deliberate. `Supervisor.stop()`
    /// terminates the process and immediately drops the `RunningService` handle; with a
    /// weak capture the tap would deallocate microseconds later and the EOF that follows
    /// the child's death would find nothing to flush into, losing exactly the dying words
    /// a supervised service is worth capturing for. Holding strongly makes the tap outlive
    /// the handle and finish its own teardown.
    ///
    /// That is a retain cycle (tap -> pipe -> file handle -> closure -> tap), and EOF is
    /// what breaks it: the empty-chunk branch drops the handler and closes the descriptor,
    /// releasing the closure and with it the tap. EOF is guaranteed once the child exits,
    /// because `Process` closes its copies of the write ends, so the cycle is bounded by
    /// the lifetime of the process and not by anything a caller has to remember to do.
    private func read(_ pipe: Pipe, as stream: ServiceLogStream) {
        pipe.fileHandleForReading.readabilityHandler = { [self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else {
                close(stream)
                return
            }
            for line in assemble(chunk, on: stream) {
                sink.append(service: service, stream: stream, text: line)
            }
        }
    }

    /// Tears one stream down: stop reading, release the held partial line, close the fd.
    ///
    /// Idempotent, because both EOF and `detach` can reach it. The descriptor is closed
    /// explicitly rather than left to deallocation: two pipes per launch is four
    /// descriptors per restart cycle, and a service that flaps under the monitor's
    /// automatic restarts would otherwise walk the supervisor into its fd limit.
    private func close(_ stream: ServiceLogStream) {
        lock.lock()
        let pipe = pipes.removeValue(forKey: stream)
        lock.unlock()
        guard let pipe else {
            return
        }
        // Ordered: drop the handler (which cancels the read source) before closing, or
        // the source can fire against a descriptor that is already gone.
        pipe.fileHandleForReading.readabilityHandler = nil
        finish(stream)
        try? pipe.fileHandleForReading.close()
    }

    /// Feeds a chunk through the stream's assembler under the lock, then emits outside it
    /// so a slow sink cannot block the other stream's reads.
    private func assemble(_ chunk: Data, on stream: ServiceLogStream) -> [String] {
        lock.lock()
        defer { lock.unlock() }
        guard var assembler = assemblers[stream] else {
            return []
        }
        let lines = assembler.consume(chunk)
        assemblers[stream] = assembler
        return lines
    }

    /// Releases a stream's trailing partial line, once.
    private func finish(_ stream: ServiceLogStream) {
        lock.lock()
        var tail: [String] = []
        if var assembler = assemblers[stream] {
            tail = assembler.flush()
            assemblers[stream] = assembler
        }
        lock.unlock()
        for line in tail {
            sink.append(service: service, stream: stream, text: line)
        }
    }
}
