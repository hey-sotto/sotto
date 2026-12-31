// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import SottoDesign
import SwiftUI
import TransportClient

/// The right half of the Devices pane: what the open device is, its identity, and the
/// one control this surface exists for (taking the device's access away).
struct DeviceDetailView: View {
    @ObservedObject var model: DevicesModel
    /// Whether the unpair confirmation is up. View-local: it is a question, not state.
    @State private var isConfirmingRevoke = false
    /// The name being typed in the rename sheet.
    @State private var labelDraft = ""
    /// The device the rename sheet was opened for.
    ///
    /// Captured rather than read back from the model on commit: the selection can move
    /// under an open sheet (a revocation elsewhere re-points it), and renaming whatever
    /// happens to be selected then would put the typed name on the wrong device.
    @State private var renameTarget: String?
    /// Whether the rename sheet is up.
    @State private var isRenaming = false

    var body: some View {
        VStack(spacing: 0) {
            if let device = model.selectedDevice {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        header(device)
                        identitySection(device)
                        accessSection(device)
                    }
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                SectionPlaceholder(
                    systemImage: "iphone",
                    title: "No device open",
                    blurb: "Pair your phone to talk to this Mac."
                )
            }
            if let notice = model.notice {
                banner(notice, systemImage: "bolt.horizontal.circle.fill", tint: SottoColor.amber)
            }
            if let message = model.errorMessage {
                banner(message, systemImage: "exclamationmark.triangle.fill", tint: SottoColor.peach)
            }
        }
        .sheet(isPresented: $isRenaming) {
            renameSheet
        }
    }

    private func header(_ device: TrustedDevice) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(device.label)
                .font(SottoFont.heading(size: 20))
                .foregroundStyle(SottoColor.mint)
                .lineLimit(1)
            Spacer()
            Text(DeviceListRow.lastSeenLabel(device.lastSeen))
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
        }
    }

    private func identitySection(_ device: TrustedDevice) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Identity")
            // The NodeId is the credential, not a display detail: it is what the
            // allowlist matches on, so it is shown in full and selectable rather than
            // abbreviated away (transport.md section 5.1).
            Text(device.nodeId)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(SottoColor.slate)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            fact("Kind", DeviceListRow.roleLabel(device.role))
            fact("Paired", DeviceDetailView.pairedLabel(device))
            fact("Paired via", device.addedVia)
            Button("Rename") {
                labelDraft = device.label
                renameTarget = device.nodeId
                isRenaming = true
            }
            .buttonStyle(.plain)
            .font(SottoFont.body(size: 12))
            .foregroundStyle(SottoColor.amber)
            .disabled(model.phase == .renaming)
        }
    }

    private func accessSection(_ device: TrustedDevice) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Access")
            // Says what revoking actually does, both halves: it drops the connection
            // the device holds right now, and re-pairing is the only way back
            // (transport.md sections 5.3 and 5.4).
            Text(
                "Unpairing takes this device off the allowlist and drops any connection it "
                    + "holds right now. Getting it back means pairing again."
            )
            .font(SottoFont.body(size: 11))
            .foregroundStyle(SottoColor.slate)
            .fixedSize(horizontal: false, vertical: true)
            Button {
                isConfirmingRevoke = true
            } label: {
                Text("Unpair this device").sottoOnPeachLabel()
            }
            .buttonStyle(.borderedProminent)
            .tint(SottoColor.peach)
            .disabled(model.phase == .revoking)
            .confirmationDialog(
                "Unpair \(device.label)?",
                isPresented: $isConfirmingRevoke,
                titleVisibility: .visible
            ) {
                Button("Unpair", role: .destructive) {
                    Task { await model.revoke(nodeId: device.nodeId) }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("It will not be able to reach this Mac until you pair it again.")
            }
        }
    }

    private var renameSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Rename device")
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
            Text("The name this Mac shows for the device. It changes nothing about its access.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextField("Device name", text: $labelDraft)
                .textFieldStyle(.roundedBorder)
                .font(SottoFont.body(size: 12))
            HStack {
                Spacer()
                Button("Cancel") { isRenaming = false }
                Button("Rename") {
                    let label = labelDraft
                    let nodeId = renameTarget
                    isRenaming = false
                    guard let nodeId else {
                        return
                    }
                    Task { await model.rename(nodeId: nodeId, to: label) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(labelDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }

    private func fact(_ label: String, _ value: String) -> some View {
        LabeledContent {
            Text(value)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
        } label: {
            Text(label)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
        }
    }

    private func sectionTitle(_ text: String) -> some View {
        Text(text)
            .font(SottoFont.heading(size: 13))
            .foregroundStyle(SottoColor.amber)
    }

    private func banner(_ message: String, systemImage: String, tint: Color) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: systemImage)
                .foregroundStyle(tint)
            Text(message)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.12))
    }

    /// When the device was paired, in the human's own locale and time zone.
    ///
    /// Absolute rather than relative, unlike last-seen: pairing happens once, and the
    /// useful reading of it is "was this the phone I set up in April" rather than how
    /// many months have passed.
    static func pairedLabel(_ device: TrustedDevice) -> String {
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: Date(timeIntervalSince1970: TimeInterval(device.addedAt)))
    }
}
