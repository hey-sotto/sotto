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

    /// The waiting stage: this device is confirmed and the other device has not answered yet.
    /// There is no Cancel: the sidecar cannot retract a sent decision, so the wait ends when
    /// the other device confirms or its window closes. The text is announced once by
    /// VoiceOver; the spinner is decorative so it never re-announces.
    struct PairingWaitingStage: View {
        static let waitingText =
            "Confirmed on this device. Waiting for the other device. "
                + "Pairing finishes when it confirms too, or ends when its window closes."

        var body: some View {
            VStack(spacing: 14) {
                ProgressView()
                    .controlSize(.small)
                    .accessibilityHidden(true)
                Text(Self.waitingText)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .onAppear {
                        // macOS has no live-region trait; post the announcement once.
                        AccessibilityNotification.Announcement(Self.waitingText).post()
                    }
            }
            .frame(maxHeight: .infinity)
        }
    }

    /// The failed stage: a plain message and a way to start again.
    struct PairingFailedStage: View {
        let message: String
        let onRetry: () -> Void

        var body: some View {
            VStack(spacing: 14) {
                PairingResult(
                    symbol: "exclamationmark.triangle.fill",
                    tint: SottoColor.peach,
                    title: "Pairing failed.",
                    detail: message
                )
                Button("Try again", action: onRetry)
                    .keyboardShortcut(.defaultAction)
            }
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
                    .sottoHeading()
                PairingQRCode(ticket: ticket)
                Text("Scan this with the Sotto app. A six-digit code will appear.")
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
        /// The digit size, following the user's text-size setting.
        ///
        /// The digits are the security decision of the whole ceremony. A fixed
        /// `.system(size:)` has no Dynamic Type ramp, unlike the bundled families, and this is
        /// exactly the wrong place to opt out of one.
        @ScaledMetric(relativeTo: .largeTitle) private var digitSize: CGFloat = 44

        var body: some View {
            VStack(spacing: 16) {
                Text("Does your phone show these digits?")
                    .font(SottoFont.heading(size: 18))
                    .foregroundStyle(SottoColor.mint)
                    .multilineTextAlignment(.center)
                    .sottoHeading()
                Text(SASFormat.grouped(sas))
                    // Deliberately the system monospaced font, not SottoFont: a security
                    // code needs fixed-width glyphs so every digit lines up for an
                    // unambiguous read against the phone's display.
                    .font(.system(size: digitSize, weight: .bold, design: .monospaced))
                    .tracking(8)
                    .foregroundStyle(SottoColor.amber)
                    .accessibilityLabel(SASFormat.spelledOut(sas))
                Text("Only confirm if the digits are identical.")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
                VStack(spacing: 9) {
                    Button("Yes, they match", action: onConfirm)
                        .keyboardShortcut(.defaultAction)
                    Button("No, they're different", role: .cancel, action: onReject)
                        .keyboardShortcut(.cancelAction)
                        .foregroundStyle(SottoColor.peach)
                }
                .frame(maxWidth: .infinity)
            }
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
                    // Deliberately the system monospaced font, not SottoFont: this shows a
                    // node id, so fixed-width glyphs keep it aligned and readable
                    // per-character rather than reflowing with proportional kerning.
                    .font(.system(.subheadline, design: .monospaced))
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

    /// Wraps a stage in the pairing window's chrome (wordmark, near-black canvas, dark
    /// scheme) so each preview reads like the real window. Preview scaffolding only.
    private struct PairingPreviewWindow<Content: View>: View {
        @ViewBuilder let content: () -> Content
        var body: some View {
            VStack(spacing: 18) {
                Text("SOTTO")
                    .font(SottoFont.wordmark(size: 13))
                    .tracking(1.5)
                    .foregroundStyle(SottoColor.slate)
                content()
            }
            .padding(28)
            .frame(minWidth: 320, minHeight: 380)
            .background(SottoColor.surface0)
            .preferredColorScheme(.dark)
        }
    }

    #Preview("Compare (SAS)") {
        PairingPreviewWindow {
            PairingCompareStage(sas: "472916", onConfirm: {}, onReject: {})
        }
    }

    #Preview("Scan (QR)") {
        PairingPreviewWindow {
            PairingScanStage(ticket: "sotto-preview-ticket-abcdef0123456789")
        }
    }

    #Preview("Paired") {
        PairingPreviewWindow {
            PairingResult(
                symbol: "checkmark.seal.fill",
                tint: SottoColor.teal,
                title: "Device paired.",
                detail: "k51qzi5uqu5dlvj2b0x1a2c3d4e5f6g7h8i9"
            )
        }
    }

    #Preview("Failed") {
        PairingPreviewWindow {
            PairingResult(
                symbol: "exclamationmark.triangle.fill",
                tint: SottoColor.peach,
                title: "Pairing failed.",
                detail: "The offer timed out before the phone confirmed."
            )
        }
    }

    #Preview("Waiting for the other device") {
        PairingPreviewWindow {
            PairingWaitingStage()
        }
    }

    #Preview("Connecting") {
        PairingPreviewWindow {
            PairingProgress(caption: "Starting pairing...")
        }
    }
#endif
