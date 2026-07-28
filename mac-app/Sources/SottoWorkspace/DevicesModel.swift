// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import TransportClient

/// The view model behind the Devices pane: which phones may reach this brain, what
/// they are called, when each last used it, and the one control that takes a device
/// away again.
///
/// It owns exactly the state the pane renders and talks to the sidecar only through
/// `DevicesService`, so the whole surface is driven by a scripted double in the unit
/// gate.
///
/// **Nothing here is optimistic.** The trust store on the Mac *is* the allowlist
/// (`docs/specs/transport.md` section 5.1), so a row is only ever what the sidecar
/// last said it holds. Writing a rename or a revocation into the list locally and
/// rolling back on the error would, for the moments in between, show a permission
/// state that is not the one enforcing anything.
@MainActor
public final class DevicesModel: ObservableObject {
    /// The trusted peers, most recently seen first.
    @Published public private(set) var devices: [TrustedDevice] = []
    /// The open device's NodeId, or nil when none is open.
    @Published public private(set) var selection: String?
    /// What the surface is doing.
    @Published public private(set) var phase: DevicesPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// A one-off confirmation worth showing after an action, or nil.
    @Published public private(set) var notice: String?

    private let service: DevicesService
    /// Guards against a slow listing landing after a newer one.
    private var listToken = 0

    /// Creates the model over its trust-store seam.
    public init(service: DevicesService) {
        self.service = service
    }

    /// The open device, or nil.
    public var selectedDevice: TrustedDevice? {
        devices.first { $0.nodeId == selection }
    }

    // MARK: - Loading

    /// Reads the trust store.
    ///
    /// Safe to call again (the pane's `task` runs it on appear, and the toolbar's
    /// Refresh runs it on demand): it keeps the open device rather than jumping back
    /// to the first row, and only closes it once the peer is no longer trusted.
    public func load() async {
        let owned = phase == .idle
        if owned {
            phase = .loading
        }
        await refresh()
        if owned, phase == .loading {
            phase = .idle
        }
    }

    /// Opens a device, or closes the open one with nil.
    public func select(_ nodeId: String?) {
        errorMessage = nil
        notice = nil
        selection = nodeId
    }

    // MARK: - Renaming

    /// Relabels a paired device.
    ///
    /// The label is trimmed here as well as in the sidecar, so the blank case is
    /// answered immediately rather than as a round trip that comes back `bad_params`.
    ///
    /// - Parameters:
    ///   - nodeId: The device to relabel.
    ///   - label: The new name.
    public func rename(nodeId: String, to label: String) async {
        errorMessage = nil
        notice = nil
        let resolved = label.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !resolved.isEmpty else {
            errorMessage = "A device needs a name."
            return
        }
        guard resolved != devices.first(where: { $0.nodeId == nodeId })?.label else {
            return
        }
        phase = .renaming
        defer { phase = .idle }
        do {
            try await service.rename(nodeId: nodeId, label: resolved)
        } catch {
            report(error)
            return
        }
        await refresh()
    }

    // MARK: - Revoking

    /// Revokes a device: it can no longer reach this Mac, and any connection it holds
    /// right now is dropped (transport.md section 5.3).
    ///
    /// - Parameter nodeId: The device to unpair.
    public func revoke(nodeId: String) async {
        errorMessage = nil
        notice = nil
        phase = .revoking
        defer { phase = .idle }
        let tornDown: Int
        do {
            tornDown = try await service.revoke(nodeId: nodeId)
        } catch {
            report(error)
            return
        }
        if tornDown > 0 {
            notice = tornDown == 1
                ? "Disconnected 1 live connection from that device."
                : "Disconnected \(tornDown) live connections from that device."
        }
        await refresh()
    }

    // MARK: - Plumbing

    /// Re-reads the trust store, dropping a late answer, and re-points the selection.
    private func refresh() async {
        listToken += 1
        let token = listToken
        do {
            let peers = try await service.devices()
            // A newer read owns the surface now, and its rows must not be overwritten
            // by this late answer.
            guard token == listToken else {
                return
            }
            devices = peers.sorted(by: DevicesModel.mostRecentFirst)
            reconcileSelection()
            // A read that worked settles the last one that did not. Otherwise the
            // banner from a sidecar that was down stays up over rows that just
            // proved it is back, and the human is told to fix something that is
            // already fixed.
            errorMessage = nil
        } catch {
            guard token == listToken else {
                return
            }
            report(error)
        }
    }

    /// Orders the list: last connected first, then never-connected, then by label.
    ///
    /// The device in daily use is the one this pane is opened to look at. A peer that
    /// has never connected sorts last rather than to the top on a nil that compares
    /// low, and the label breaks ties so the order is stable between reads.
    private static func mostRecentFirst(_ lhs: TrustedDevice, _ rhs: TrustedDevice) -> Bool {
        switch (lhs.lastSeen, rhs.lastSeen) {
        case let (left?, right?) where left != right:
            left > right
        case (_?, nil):
            true
        case (nil, _?):
            false
        default:
            (lhs.label, lhs.nodeId) < (rhs.label, rhs.nodeId)
        }
    }

    /// Points the surface at something sensible after the listing changed under it.
    private func reconcileSelection() {
        if let selection, devices.contains(where: { $0.nodeId == selection }) {
            return
        }
        selection = devices.first?.nodeId
    }

    /// Records a failure in words the pane can show.
    private func report(_ error: Error) {
        errorMessage = describeWorkspaceError(error)
    }
}
