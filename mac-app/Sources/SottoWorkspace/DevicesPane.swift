// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI
import TransportClient

/// The Devices section of the workspace: which devices may reach this brain on the
/// left, and what the open one is (plus the control that takes its access away) on
/// the right.
///
/// All the behavior lives in `DevicesModel`; this is the rendering plus the pairing
/// button, which is the executable's job rather than the trust store's.
public struct DevicesPane: View {
    @ObservedObject private var model: DevicesModel
    private let onPair: () -> Void

    /// Creates the pane over its model.
    ///
    /// - Parameters:
    ///   - model: The trust-store surface.
    ///   - onPair: Opens the pairing window. Pairing adds a device; this pane manages
    ///     the ones already added, so the two stay separate.
    public init(model: DevicesModel, onPair: @escaping () -> Void) {
        self.model = model
        self.onPair = onPair
    }

    public var body: some View {
        HStack(spacing: 0) {
            deviceList
                .frame(width: 300)
                .background(SottoColor.surface0)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            DeviceDetailView(model: model)
                .frame(maxWidth: .infinity)
        }
        .background(SottoColor.surface0)
        .task {
            await model.load()
        }
    }

    private var deviceList: some View {
        VStack(spacing: 0) {
            Button(action: onPair) {
                Label("Pair a device", systemImage: "plus.circle")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(SottoColor.amber)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if model.devices.isEmpty {
                emptyList
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.devices) { device in
                            row(device)
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    private var emptyList: some View {
        VStack(spacing: 8) {
            Text("No paired devices")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            // The allowlist being empty is the secure default, not a fault, and the
            // pane says so rather than reading like something failed to load.
            Text("Nothing can reach this Mac yet. Pair your phone to change that.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slateDim)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.horizontal, 16)
    }

    private func row(_ device: TrustedDevice) -> some View {
        let isSelected = model.selection == device.nodeId
        return Button {
            model.select(device.nodeId)
        } label: {
            DeviceListRow(device: device, isSelected: isSelected)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isSelected ? SottoColor.amber.opacity(0.3) : Color.clear)
        )
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
        .contextMenu {
            Button("Unpair", role: .destructive) {
                Task { await model.revoke(nodeId: device.nodeId) }
            }
        }
    }
}

#Preview {
    DevicesPane(model: DevicesModel(service: PreviewDevicesService()), onPair: {})
        .frame(width: 900, height: 620)
        .preferredColorScheme(.dark)
}

/// A canned `DevicesService` so the pane previews with no sidecar.
private struct PreviewDevicesService: DevicesService {
    func devices() async throws -> [TrustedDevice] {
        [
            TrustedDevice(
                nodeId: "a91c7f2b4d6e8f0a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f607182",
                label: "Pixel 8 (work)",
                addedAt: 1_782_931_200,
                lastSeen: 1_782_934_800
            ),
            TrustedDevice(
                nodeId: "d75a3fe0119922aabbccddeeff00112233445566778899aabbccddeeff001122",
                label: "Old tablet",
                addedAt: 1_775_000_000
            ),
        ]
    }

    func rename(nodeId _: String, label _: String) async throws {}

    func revoke(nodeId _: String) async throws -> Int {
        0
    }
}
