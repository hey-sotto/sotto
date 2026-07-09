// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A newline-delimited-JSON control channel to the sidecar (transport.md section 2.2).
///
/// One JSON object per line, UTF-8, `\n` terminated. The channel is a dumb byte pipe:
/// it carries whole lines and imposes no framing beyond the newline. `SidecarSession`
/// layers the request/response and event semantics on top. A fake conforming type lets
/// the session logic be tested without a live socket.
public protocol ControlChannel: Sendable {
    /// Writes one control line, appending the terminating newline.
    ///
    /// - Parameter line: The JSON object, without a trailing newline.
    func send(_ line: String) async throws

    /// Reads the next control line, without its terminating newline.
    ///
    /// - Returns: The next line, or `nil` once the stream has ended.
    func recvLine() async throws -> String?
}

/// A `ControlChannel` over a connected Unix domain socket.
///
/// The socket is the trust boundary: anything that can open it is already local and
/// authorized (transport.md section 2.2), so there is no token exchange here.
///
/// Reads and writes run on separate serial dispatch queues, so the blocking POSIX
/// syscalls never occupy a Swift cooperative-pool thread (the async methods suspend on a
/// continuation instead) and a write can proceed while a read is parked. That second
/// property matters for pairing: `pair.cancel` must be sendable while `awaitSas` is still
/// blocked waiting for the phone to scan (transport.md sections 2.6 and 4.2). Reads are
/// buffered so a single `read` that returns several lines, or a line split across two
/// reads, is reassembled correctly.
public final class UnixControlChannel: ControlChannel, @unchecked Sendable {
    private let fileDescriptor: Int32
    private let readQueue = DispatchQueue(label: "com.doyled-it.sotto.sidecar.control.read")
    private let writeQueue = DispatchQueue(label: "com.doyled-it.sotto.sidecar.control.write")

    // Touched only on `readQueue`, which is serial, so no further synchronization.
    private var buffer: [UInt8] = []
    private var reachedEndOfStream = false

    /// Wraps an already-connected socket file descriptor.
    ///
    /// The channel takes ownership and closes it on deinit. This is the designated
    /// initializer; tests use it with a `socketpair` to exercise the byte plumbing.
    ///
    /// - Parameter fileDescriptor: A connected `SOCK_STREAM` descriptor.
    init(fileDescriptor: Int32) {
        self.fileDescriptor = fileDescriptor
    }

    /// Connects to the sidecar control socket.
    ///
    /// - Parameter path: The Unix domain socket path (transport.md section 2.2).
    /// - Throws: `SidecarError.connectionFailed` if the socket cannot be created or
    ///   reached, or if `path` does not fit a `sockaddr_un`.
    public convenience init(path: String) throws {
        let descriptor = socket(AF_UNIX, SOCK_STREAM, 0)
        guard descriptor >= 0 else {
            throw SidecarError.connectionFailed("socket() failed: \(String(cString: strerror(errno)))")
        }

        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let capacity = MemoryLayout.size(ofValue: address.sun_path)
        let pathBytes = Array(path.utf8)
        guard pathBytes.count < capacity else {
            close(descriptor)
            throw SidecarError.connectionFailed("socket path too long: \(path)")
        }
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            raw.copyBytes(from: pathBytes)
            raw[pathBytes.count] = 0
        }

        let length = socklen_t(MemoryLayout<sockaddr_un>.size)
        let connected = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { generic in
                connect(descriptor, generic, length)
            }
        }
        guard connected == 0 else {
            let reason = String(cString: strerror(errno))
            close(descriptor)
            throw SidecarError.connectionFailed("connect(\(path)) failed: \(reason)")
        }

        self.init(fileDescriptor: descriptor)
    }

    deinit {
        close(fileDescriptor)
    }

    public func send(_ line: String) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            writeQueue.async {
                do {
                    try self.writeAll(Array(line.utf8) + [0x0A])
                    continuation.resume()
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    public func recvLine() async throws -> String? {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<String?, Error>) in
            readQueue.async {
                do {
                    try continuation.resume(returning: self.readLine())
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    /// Writes every byte, looping over partial writes. Runs on `writeQueue`.
    private func writeAll(_ bytes: [UInt8]) throws {
        var written = 0
        try bytes.withUnsafeBytes { raw in
            let base = raw.bindMemory(to: UInt8.self).baseAddress!
            while written < bytes.count {
                let count = write(fileDescriptor, base + written, bytes.count - written)
                guard count > 0 else {
                    throw SidecarError.closed
                }
                written += count
            }
        }
    }

    /// Returns the next buffered line, reading more from the socket as needed. Runs on
    /// `readQueue`, which owns `buffer` and `reachedEndOfStream`.
    private func readLine() throws -> String? {
        while true {
            if let newline = buffer.firstIndex(of: 0x0A) {
                let lineBytes = Array(buffer[..<newline])
                buffer.removeSubrange(...newline)
                return String(bytes: lineBytes, encoding: .utf8) ?? ""
            }
            if reachedEndOfStream {
                guard !buffer.isEmpty else {
                    return nil
                }
                let lineBytes = buffer
                buffer.removeAll()
                return String(bytes: lineBytes, encoding: .utf8) ?? ""
            }
            try readChunk()
        }
    }

    /// Reads one chunk from the socket into the buffer, marking end of stream on 0.
    private func readChunk() throws {
        var chunk = [UInt8](repeating: 0, count: 4096)
        let count = read(fileDescriptor, &chunk, chunk.count)
        if count < 0 {
            throw SidecarError.closed
        }
        if count == 0 {
            reachedEndOfStream = true
            return
        }
        buffer.append(contentsOf: chunk[0 ..< count])
    }
}
