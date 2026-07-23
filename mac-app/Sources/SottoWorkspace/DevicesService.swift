// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import TransportClient

/// Everything the Devices surface needs from the sidecar's trust store.
///
/// A protocol rather than the session itself so `DevicesModel` is driven by an
/// in-memory double in the unit gate: listing, renaming, and revoking are all
/// exercised with no sidecar, no iroh endpoint, and no paired phone.
public protocol DevicesService: Sendable {
    /// The trusted (non-revoked) peers (transport.md section 2.6).
    func devices() async throws -> [TrustedDevice]

    /// Relabels one trusted peer (transport.md section 5.5).
    func rename(nodeId: String, label: String) async throws

    /// Revokes a peer, unpairing it from this Mac (transport.md section 5.3).
    ///
    /// - Returns: How many live connections the revocation tore down.
    func revoke(nodeId: String) async throws -> Int
}

/// `DevicesService` over the local sidecar control socket.
///
/// Every call opens its own greeted session rather than holding one open, mirroring
/// how pairing connects: the control socket is cheap and local, whereas a long-lived
/// session would have to survive the sidecar being restarted from the Services pane
/// (which the supervisor does routinely) with no gain to show for it.
public struct SidecarDevicesService: DevicesService {
    private let connect: @Sendable () async throws -> TrustDriver

    /// Creates the adapter over a driver factory.
    ///
    /// - Parameter connect: Opens the control channel and returns a greeted driver.
    ///   Called once per operation.
    public init(connect: @escaping @Sendable () async throws -> TrustDriver) {
        self.connect = connect
    }

    public func devices() async throws -> [TrustedDevice] {
        try await connect().trustList()
    }

    public func rename(nodeId: String, label: String) async throws {
        try await connect().trustRename(nodeId: nodeId, label: label)
    }

    public func revoke(nodeId: String) async throws -> Int {
        try await connect().trustRevoke(nodeId: nodeId).tornDown
    }
}
