// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One entry of the sidecar's trust store, as `trust.list` returns it
/// (`docs/specs/transport.md` sections 5.1 and 5.5).
///
/// On the Mac this file *is* the allowlist, so a row here is a device that may dial
/// this brain. Field names mirror the wire JSON.
public struct TrustedDevice: Sendable, Equatable, Identifiable, Decodable {
    /// The peer's NodeId, lowercase hex. The credential and the stable identity.
    public let nodeId: String
    /// The human label, set at pairing time and editable afterwards.
    public let label: String
    /// The peer's role at pairing time, `dialer` for a phone.
    public let role: String
    /// Unix seconds when the peer was paired.
    public let addedAt: Int
    /// The pairing method tag, `pair-sas-v1` today.
    public let addedVia: String
    /// Unix seconds this peer last connected, or nil if it never has.
    ///
    /// Optional rather than defaulted to the pairing time: "paired but never used"
    /// is exactly the state worth showing plainly rather than dressing up as a
    /// connection that did not happen.
    public let lastSeen: Int?

    /// The NodeId, which is unique per device by construction.
    public var id: String {
        nodeId
    }

    /// Creates a device value. Useful for building fakes and previews.
    public init(
        nodeId: String,
        label: String,
        role: String = "dialer",
        addedAt: Int = 0,
        addedVia: String = "pair-sas-v1",
        lastSeen: Int? = nil
    ) {
        self.nodeId = nodeId
        self.label = label
        self.role = role
        self.addedAt = addedAt
        self.addedVia = addedVia
        self.lastSeen = lastSeen
    }

    private enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case label
        case role
        case addedAt = "added_at"
        case addedVia = "added_via"
        case lastSeen = "last_seen"
    }
}

/// The `trust.revoke` result (transport.md section 8.4).
public struct RevokedPeer: Sendable, Equatable, Decodable {
    /// The NodeId that is no longer admitted.
    public let revokedNodeId: String
    /// How many live connections from that peer the call dropped.
    ///
    /// Worth surfacing: revocation is immediate, not lazy, so a non-zero count is
    /// the difference between "it will not come back" and "it was cut off mid-turn".
    public let tornDown: Int

    /// Creates a revocation result. Useful for building fakes and previews.
    public init(revokedNodeId: String, tornDown: Int = 0) {
        self.revokedNodeId = revokedNodeId
        self.tornDown = tornDown
    }

    private enum CodingKeys: String, CodingKey {
        case revokedNodeId = "revoked_node_id"
        case tornDown = "torn_down"
    }
}

/// The `trust.list` envelope. Internal: callers get the peers, not the wrapper.
private struct TrustListResult: Decodable {
    let peers: [TrustedDevice]
}

/// The `trust.rename` result. Internal: the caller already knows what it asked for,
/// and the surface re-reads the listing rather than trusting an echo.
private struct RenamedPeer: Decodable {
    let nodeId: String

    private enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
    }
}

/// The trust-administration surface the Devices pane drives (transport.md 2.6).
///
/// Split out from `PairingDriver` because it is a different job: pairing adds a
/// device once, this manages the ones already there. A protocol so the workspace
/// model is tested against a fake with no live sidecar.
public protocol TrustDriver: Sendable {
    /// The trusted (non-revoked) peers, newest label and last-seen included.
    func trustList() async throws -> [TrustedDevice]

    /// Relabels one trusted peer.
    ///
    /// The sidecar trims the label and refuses an empty or over-long one with
    /// `bad_params`, so the display name stays something a list can render.
    func trustRename(nodeId: String, label: String) async throws

    /// Revokes a peer, tearing down any live connection it holds (transport 5.3).
    func trustRevoke(nodeId: String) async throws -> RevokedPeer
}

extension SidecarSession: TrustDriver {}

public extension SidecarSession {
    /// Reads the trust store (transport.md sections 2.6 and 5.1).
    ///
    /// - Returns: The trusted peers. Revoked ones are not listed; the sidecar keeps
    ///   them for the audit trail only.
    func trustList() async throws -> [TrustedDevice] {
        let result: TrustListResult = try await call(method: "trust.list", params: [:])
        return result.peers
    }

    /// Relabels a trusted peer (transport.md section 5.5).
    ///
    /// - Parameters:
    ///   - nodeId: The peer to relabel.
    ///   - label: The new human label.
    func trustRename(nodeId: String, label: String) async throws {
        _ = try await call(
            method: "trust.rename",
            params: ["node_id": .string(nodeId), "label": .string(label)]
        ) as RenamedPeer
    }

    /// Revokes a peer, unpairing it from this Mac (transport.md section 5.3).
    ///
    /// - Parameter nodeId: The peer to revoke.
    /// - Returns: The revoked NodeId and how many live connections were dropped.
    func trustRevoke(nodeId: String) async throws -> RevokedPeer {
        try await call(method: "trust.revoke", params: ["node_id": .string(nodeId)])
    }
}
