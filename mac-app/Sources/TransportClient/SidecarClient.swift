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
    /// The operation is declared but not yet wired to the sidecar socket.
    case notImplemented
}

/// A placeholder control-channel client for the iroh sidecar.
///
/// The real client will open the local socket, speak the NDJSON control protocol,
/// and upgrade a connection to a raw data tunnel (see `docs/specs/transport.md`).
/// For now it only carries the socket path so the app shell and its tests have a
/// concrete boundary to build against.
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

    /// Performs the control-channel `hello` handshake.
    ///
    /// Not yet implemented: the socket transport lands with the sidecar wiring.
    ///
    /// - Throws: `SidecarError.notImplemented` until the transport is connected.
    public func hello() throws {
        throw SidecarError.notImplemented
    }
}
