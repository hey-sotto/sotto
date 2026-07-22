// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import TransportClient

/// Supplies the value stamped into the `X-Sotto-Peer` header on every request.
///
/// The orchestrator requires that header on its non-probe surface as a fail-closed
/// backstop: a request without it did not come through the sidecar, so it is refused
/// (`docs/specs/audio.md` sections 2.1 and 9). The mac-app is not a remote peer, but
/// it is a client of that same surface, so it identifies itself rather than asking
/// the deployment to open the `SOTTO_ALLOW_MISSING_PEER` escape hatch, which would
/// disable the backstop for every local process on the Mac.
public protocol PeerIdentityProvider: Sendable {
    /// The peer identity to stamp. Resolved once and cached by conformers that have
    /// to ask the sidecar for it.
    func peerIdentity() async throws -> String
}

/// A fixed identity, for previews, tests, and deployments that pin the value.
public struct StaticPeerIdentity: PeerIdentityProvider {
    private let value: String

    /// Creates a provider returning `value` forever.
    public init(_ value: String) {
        self.value = value
    }

    public func peerIdentity() async throws -> String {
        value
    }
}

/// The Mac's own iroh EndpointId, read from the local sidecar's `hello`.
///
/// Using the Mac's own NodeId is the honest answer to "which peer is this request
/// from": it is the Mac itself, not the phone. The value is resolved on first use
/// and cached, so the steady-state request path never touches the control socket.
public actor SidecarPeerIdentity: PeerIdentityProvider {
    private let client: SidecarClient
    private let clientName: String
    private let clientVersion: String
    private var cached: String?

    /// Creates a provider over the local sidecar control socket.
    ///
    /// - Parameters:
    ///   - client: The sidecar control client. Defaults to the standard socket.
    ///   - clientName: The short client identifier sent in `hello`.
    ///   - clientVersion: The mac-app version string sent in `hello`.
    public init(
        client: SidecarClient = SidecarClient(),
        clientName: String = "mac-app",
        clientVersion: String
    ) {
        self.client = client
        self.clientName = clientName
        self.clientVersion = clientVersion
    }

    public func peerIdentity() async throws -> String {
        if let cached {
            return cached
        }
        let session = try await client.connect()
        let hello = try await session.hello(client: clientName, clientVersion: clientVersion)
        cached = hello.nodeId
        return hello.nodeId
    }
}
