// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

#if canImport(SwiftUI)
    import SottoDesign
    import SwiftUI

    /// The branded pairing window: a small staged ceremony over `PairingModel.state`.
    ///
    /// Scan (the QR is the hero) leads to Compare (the six-digit SAS fills the window) and
    /// then Paired. The QR carries reachability; the SAS authenticates the channel, so the
    /// human only confirms once the digits match the phone's. Reject is the safe default.
    public struct PairingView: View {
        @ObservedObject private var model: PairingModel

        /// Creates the view over a pairing model.
        ///
        /// - Parameter model: The model whose state drives the UI.
        public init(model: PairingModel) {
            self.model = model
        }

        public var body: some View {
            VStack(spacing: 18) {
                Text("SOTTO")
                    .font(SottoFont.wordmark(size: 13))
                    .tracking(1.5)
                    .foregroundStyle(SottoColor.slate)
                content
            }
            .padding(28)
            .frame(minWidth: 320, minHeight: 380)
            .background(SottoColor.surface0)
            // The window is always branded dark, regardless of the system appearance, so
            // the titlebar and system-drawn controls (spinner, focus rings, button chrome)
            // match the fixed dark canvas instead of following Light Mode.
            .preferredColorScheme(.dark)
            // Closing the window aborts an in-flight pairing so it does not linger with an
            // open offer on the sidecar; a no-op once pairing has settled.
            .onDisappear { model.cancel() }
        }

        @ViewBuilder private var content: some View {
            switch model.state {
            case .idle, .connecting:
                PairingProgress(caption: "Starting pairing...")
            case let .awaitingScan(ticket):
                PairingScanStage(ticket: ticket)
            case let .awaitingConfirmation(_, sas, _):
                PairingCompareStage(
                    sas: sas,
                    onConfirm: { Task { await model.confirm() } },
                    onReject: { Task { await model.reject() } }
                )
            case .confirming:
                PairingProgress(caption: "Finishing...")
            case let .paired(nodeId):
                PairingResult(
                    symbol: "checkmark.seal.fill",
                    tint: SottoColor.teal,
                    title: "Device paired.",
                    detail: nodeId
                )
            case .cancelled:
                Text("Pairing cancelled.")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
            case let .failed(message):
                PairingResult(
                    symbol: "exclamationmark.triangle.fill",
                    tint: SottoColor.peach,
                    title: "Pairing failed.",
                    detail: message
                )
            }
        }
    }
#endif
