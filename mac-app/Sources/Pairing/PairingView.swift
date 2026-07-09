// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

#if canImport(SwiftUI)
    import SwiftUI

    /// The menu-bar pairing window: a QR of the ticket, the SAS to compare, and Confirm.
    ///
    /// It renders whatever `PairingModel.state` currently is (transport.md section 4.2). The
    /// QR carries reachability; the six digits authenticate the channel, so the human only
    /// presses Confirm once the digits match the phone's.
    public struct PairingView: View {
        @ObservedObject private var model: PairingModel

        /// Creates the view over a pairing model.
        ///
        /// - Parameter model: The model whose state drives the UI.
        public init(model: PairingModel) {
            self.model = model
        }

        public var body: some View {
            VStack(spacing: 16) {
                Text("Pair a device")
                    .font(.headline)
                content
            }
            .padding(24)
            .frame(minWidth: 320, minHeight: 380)
        }

        @ViewBuilder private var content: some View {
            switch model.state {
            case .idle, .connecting:
                ProgressView("Starting pairing...")
            case let .awaitingScan(ticket):
                VStack(spacing: 12) {
                    qrCode(for: ticket)
                    Text("Scan this code with the SOTTO app. A 6-digit code will appear.")
                        .font(.callout)
                        .multilineTextAlignment(.center)
                }
            case let .awaitingConfirmation(ticket, sas, _):
                VStack(spacing: 12) {
                    qrCode(for: ticket)
                    Text("Confirm this code matches the one on your phone:")
                        .multilineTextAlignment(.center)
                    Text(sas)
                        .font(.system(.largeTitle, design: .monospaced))
                        .bold()
                    Button("Confirm") {
                        Task { await model.confirm() }
                    }
                    .keyboardShortcut(.defaultAction)
                }
            case .confirming:
                ProgressView("Confirming...")
            case let .paired(nodeId):
                VStack(spacing: 8) {
                    Image(systemName: "checkmark.seal.fill")
                        .font(.largeTitle)
                        .foregroundStyle(.green)
                    Text("Device paired.")
                    Text(nodeId)
                        .font(.footnote)
                        .monospaced()
                        .foregroundStyle(.secondary)
                }
            case .cancelled:
                Text("Pairing cancelled.")
            case let .failed(message):
                VStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.largeTitle)
                        .foregroundStyle(.orange)
                    Text("Pairing failed.")
                    Text(message)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
            }
        }

        @ViewBuilder private func qrCode(for ticket: String) -> some View {
            if let image = QRCode.cgImage(for: ticket) {
                Image(decorative: image, scale: 1)
                    .interpolation(.none)
                    .resizable()
                    .frame(width: 200, height: 200)
            } else {
                Color.secondary
                    .frame(width: 200, height: 200)
            }
        }
    }
#endif
