// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The Mac transcription switch at the foot of the Models list: off by default, with the
/// first-run notice, the model download progress, and a plain failure line with a retry.
struct MacTranscriptionSection: View {
    @ObservedObject var model: MacTranscriptionModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Mac transcription")
                    .font(SottoFont.body(size: 11, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Spacer(minLength: 0)
                Toggle("Mac transcription", isOn: switchBinding)
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .tint(SottoColor.amber)
                    .disabled(isBusy)
            }
            Text(statusLine)
                .font(SottoFont.body(size: 10))
                .foregroundStyle(statusColor)
                .fixedSize(horizontal: false, vertical: true)
            progress
            actions
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(SottoColor.surface1)
        .accessibilityElement(children: .contain)
    }

    private var isBusy: Bool {
        switch model.phase {
        case .installing, .stopping, .starting: true
        default: false
        }
    }

    private var switchBinding: Binding<Bool> {
        Binding(
            get: { model.isOn || model.phase == .confirming },
            set: { wantsOn in
                Task { wantsOn ? await model.requestEnable() : await model.disable() }
            }
        )
    }

    private var statusLine: String {
        switch model.phase {
        case .off: "Off. Your phone transcribes on its own."
        case .confirming: model.notice
        case let .installing(step): Self.words(for: step)
        case .stopping: "Stopping. Finishing the current step."
        case .starting: "Starting the speech service."
        case .active: "On. Audio from your paired phone is transcribed on this Mac."
        case let .failed(message): message
        }
    }

    private var statusColor: Color {
        if case .failed = model.phase {
            return SottoColor.peach
        }
        return SottoColor.slate
    }

    @ViewBuilder private var progress: some View {
        if case .stopping = model.phase {
            ProgressView()
                .progressViewStyle(.linear)
                .tint(SottoColor.amber)
                .accessibilityLabel("Stopping")
        } else if case .starting = model.phase {
            ProgressView()
                .progressViewStyle(.linear)
                .tint(SottoColor.amber)
                .accessibilityLabel("Starting the speech service")
        } else if case let .installing(step) = model.phase {
            if case let .downloading(fraction) = step, let fraction {
                ProgressView(value: fraction, total: 1)
                    .progressViewStyle(.linear)
                    .tint(SottoColor.amber)
                    .accessibilityLabel("Downloading the speech model")
                    .accessibilityValue("\(Int((fraction * 100).rounded())) percent")
            } else {
                ProgressView()
                    .progressViewStyle(.linear)
                    .tint(SottoColor.amber)
                    .accessibilityLabel("Preparing the speech model")
            }
        }
    }

    @ViewBuilder private var actions: some View {
        switch model.phase {
        case .confirming:
            HStack(spacing: 12) {
                Button("Turn on and download") { Task { await model.confirmEnable() } }
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                Button("Not now") { model.cancelEnable() }
                    .buttonStyle(.plain)
                    .foregroundStyle(SottoColor.slate)
            }
            .font(SottoFont.body(size: 11))
        case .installing:
            Button("Cancel") { model.cancelInstall() }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .accessibilityHint("Stops the download. Turning it on again resumes where it stopped.")
        case .failed:
            Button("Try again") { Task { await model.retry() } }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.amber)
        default:
            EmptyView()
        }
    }

    /// The step in words, with the percentage while the size is known.
    static func words(for step: RecognizerInstallProgress) -> String {
        switch step {
        case let .downloading(fraction):
            if let fraction {
                "Downloading the speech model, \(Int((fraction * 100).rounded()))%."
            } else {
                "Downloading the speech model."
            }
        case .verifying: "Checking the download."
        case .extracting: "Unpacking the model."
        }
    }
}
