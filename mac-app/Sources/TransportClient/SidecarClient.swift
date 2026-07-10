// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Constants shared with the Rust sidecar's local control protocol.
///
/// These mirror the transport contract in `docs/specs/transport.md`. They are the
/// stable product vocabulary the mac-app uses when it talks to the sidecar over the
/// Unix domain socket.
public enum SidecarConstants {
    /// The single control-protocol version the mac-app negotiates in `hello`.
    public static let protocolVersion = 1

    /// ALPN for the opaque data tunnel (orchestrator HTTP/SSE rides this).
    public static let dataALPN = "sotto/data/1"

    /// ALPN for the single-shot pairing handshake.
    public static let pairingALPN = "sotto/pair/1"

    /// Default Unix domain socket the Mac sidecar listens on.
    ///
    /// `~/Library/Application Support/SOTTO/sidecar.sock`, expanded against the
    /// current user's home directory. The socket, not a token, is the trust
    /// boundary: anything that can open it is already local and authorized.
    public static var defaultSocketPath: String {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return
            home
                .appendingPathComponent("Library/Application Support/SOTTO/sidecar.sock")
                .path
    }
}

/// Errors surfaced by the sidecar control client.
public enum SidecarError: Error, Equatable {
    /// The control socket could not be opened or connected. The string carries the
    /// underlying reason for logs, not for branching on.
    case connectionFailed(String)

    /// A control-channel line was not the expected NDJSON shape (transport.md 2.3).
    case malformedMessage

    /// The control channel reached end of stream before the expected response.
    case closed

    /// The sidecar returned a structured error. Callers switch on `code`, never on
    /// `message` (the closed set is transport.md section 2.4).
    case rpc(code: String, message: String)
}

/// A control-channel client for the iroh sidecar.
///
/// It names where the sidecar listens and opens a live `SidecarSession` on demand.
/// The session speaks the NDJSON control protocol over the Unix domain socket (see
/// `docs/specs/transport.md` section 2).
public struct SidecarClient: Sendable {
    /// Filesystem path of the sidecar's control socket.
    public let socketPath: String

    /// Creates a client pointed at a sidecar socket.
    ///
    /// - Parameter socketPath: The Unix domain socket to reach the sidecar on.
    ///   Defaults to the standard per-user path.
    public init(socketPath: String = SidecarConstants.defaultSocketPath) {
        self.socketPath = socketPath
    }

    /// Opens the control socket and returns a session ready for `hello`.
    ///
    /// The blocking socket connect runs off the cooperative thread pool (see
    /// `UnixControlChannel.connect(path:)`).
    ///
    /// - Returns: A `SidecarSession` bound to a freshly connected control channel.
    /// - Throws: `SidecarError.connectionFailed` if the socket cannot be reached.
    public func connect() async throws -> SidecarSession {
        let channel = try await UnixControlChannel.connect(path: socketPath)
        return SidecarSession(channel: channel)
    }
}
