// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import TransportClient

// Test doubles for the Devices surface. Internal, like the Chats, Projects, Memory,
// and Models doubles, so any file in this target can use them.

/// A scripted `DevicesService`: the whole trust-management surface with no sidecar,
/// no iroh endpoint, and no paired phone.
///
/// `@unchecked Sendable` with no lock, like the other workspace doubles: every call
/// comes from `DevicesModel`, which is main-actor isolated.
final class FakeDevicesService: DevicesService, @unchecked Sendable {
    /// What the next `devices()` answers.
    var devices: [TrustedDevice] = []
    /// Fails the next `devices()` call.
    var listFailure: Error?
    /// Fails the next `rename` call.
    var renameFailure: Error?
    /// Fails the next `revoke` call.
    var revokeFailure: Error?
    /// How many live connections the next `revoke` reports tearing down.
    var tornDown = 0
    /// When true `devices()` parks until `releaseList()` is called, so a test can
    /// land a newer read while an older one is still in flight.
    var parksList = false

    private(set) var listCalls = 0
    private(set) var renames: [(nodeId: String, label: String)] = []
    private(set) var revoked: [String] = []

    // The gate is sticky, like the Memories and Models doubles': a release that
    // arrives before the call has parked is remembered rather than lost.
    private var listGate: CheckedContinuation<Void, Never>?
    private var listReleased = false

    func devices() async throws -> [TrustedDevice] {
        listCalls += 1
        // Captured on the way in, so a parked read answers with the list as it was
        // when it started rather than with whatever a later test line left behind.
        let answer = devices
        if parksList, !listReleased {
            await withCheckedContinuation { listGate = $0 }
        }
        if let listFailure {
            throw listFailure
        }
        return answer
    }

    /// Lets a parked (or about to park) `devices()` call finish.
    func releaseList() {
        listReleased = true
        listGate?.resume()
        listGate = nil
    }

    func rename(nodeId: String, label: String) async throws {
        renames.append((nodeId: nodeId, label: label))
        if let renameFailure {
            throw renameFailure
        }
        devices = devices.map { device in
            device.nodeId == nodeId
                ? TrustedDevice(
                    nodeId: device.nodeId,
                    label: label,
                    role: device.role,
                    addedAt: device.addedAt,
                    addedVia: device.addedVia,
                    lastSeen: device.lastSeen
                )
                : device
        }
    }

    func revoke(nodeId: String) async throws -> Int {
        revoked.append(nodeId)
        if let revokeFailure {
            throw revokeFailure
        }
        devices = devices.filter { $0.nodeId != nodeId }
        return tornDown
    }
}

/// A failure a fake can be scripted with, distinct from `SidecarError` so a test can
/// tell "the seam failed" from "the control protocol failed".
enum FakeDevicesFailure: Error, Equatable {
    case boom
}

/// Builds a trusted-device value for a test or a preview.
func makeTrustedDevice(
    _ nodeId: String,
    label: String = "Pixel 8",
    role: String = "dialer",
    addedAt: Int = 1_782_931_200,
    lastSeen: Int? = nil
) -> TrustedDevice {
    TrustedDevice(
        nodeId: nodeId,
        label: label,
        role: role,
        addedAt: addedAt,
        addedVia: "pair-sas-v1",
        lastSeen: lastSeen
    )
}
