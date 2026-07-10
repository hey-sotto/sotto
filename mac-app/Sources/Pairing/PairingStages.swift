// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

#if canImport(SwiftUI)
    import SottoDesign
    import SwiftUI

    /// A quiet progress caption for the connecting and confirming states.
    struct PairingProgress: View {
        let caption: String
        var body: some View {
            VStack(spacing: 12) {
                ProgressView()
                    .controlSize(.small)
                Text(caption)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
            }
            .frame(maxHeight: .infinity)
        }
    }

    /// The Scan stage: the QR is the hero, with one line of guidance.
    struct PairingScanStage: View {
        let ticket: String
        var body: some View {
            VStack(spacing: 16) {
                Text("Pair a device")
                    .font(SottoFont.heading(size: 21))
                    .foregroundStyle(SottoColor.mint)
                PairingQRCode(ticket: ticket)
                Text("Scan this with the SOTTO app. A six-digit code will appear.")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
                    .multilineTextAlignment(.center)
            }
        }
    }

    /// The Compare stage: the security moment. The six digits fill the window; reject is
    /// the safe default (Esc also rejects). Confirm is the primary, default action.
    struct PairingCompareStage: View {
        let sas: String
        let onConfirm: () -> Void
        let onReject: () -> Void

        var body: some View {
            VStack(spacing: 16) {
                Text("Does your phone show these digits?")
                    .font(SottoFont.heading(size: 18))
                    .foregroundStyle(SottoColor.mint)
                    .multilineTextAlignment(.center)
                Text(grouped)
                    .font(.system(size: 44, weight: .bold, design: .monospaced))
                    .tracking(8)
                    .foregroundStyle(SottoColor.teal)
                    .accessibilityLabel(spelledOut)
                Text("Only confirm if the digits are identical.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
                VStack(spacing: 9) {
                    Button("Yes, they match", action: onConfirm)
                        .keyboardShortcut(.defaultAction)
                    Button("No, they're different", role: .cancel, action: onReject)
                        .foregroundStyle(SottoColor.peach)
                }
                .frame(maxWidth: .infinity)
            }
        }

        /// The SAS grouped 3 + 3 for legibility (a six-digit code splits cleanly).
        private var grouped: String {
            let digits = sas.filter { !$0.isWhitespace }
            guard digits.count == 6 else {
                return sas
            }
            let mid = digits.index(digits.startIndex, offsetBy: 3)
            return "\(digits[..<mid]) \(digits[mid...])"
        }

        /// Digit-by-digit reading so VoiceOver never says "four hundred seventy-two".
        private var spelledOut: String {
            sas.filter { !$0.isWhitespace }.map(String.init).joined(separator: " ")
        }
    }

    /// A terminal result view (paired or failed): a symbol, a title, and a mono detail.
    struct PairingResult: View {
        let symbol: String
        let tint: Color
        let title: String
        let detail: String

        var body: some View {
            VStack(spacing: 10) {
                Image(systemName: symbol)
                    .font(.largeTitle)
                    .foregroundStyle(tint)
                Text(title)
                    .font(SottoFont.body(size: 14, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Text(detail)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(SottoColor.slate)
                    .multilineTextAlignment(.center)
                    .textSelection(.enabled)
            }
            .frame(maxHeight: .infinity)
        }
    }

    /// The QR image for a ticket, or a neutral placeholder if rendering fails.
    struct PairingQRCode: View {
        let ticket: String
        var body: some View {
            if let image = QRCode.cgImage(for: ticket) {
                Image(decorative: image, scale: 1)
                    .interpolation(.none)
                    .resizable()
                    .frame(width: 200, height: 200)
                    .background(SottoColor.mint)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            } else {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(SottoColor.surface2)
                    .frame(width: 200, height: 200)
            }
        }
    }
#endif
