// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The download row: what is being pulled, how far along it is, and how it ended.
///
/// One row, not a sheet: a model pull runs for minutes over a home link, and a modal
/// would either trap the human in it or hide the only thing telling them it is alive.
struct ModelDownloadRow: View {
    let download: ModelDownload
    let onCancel: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(download.tag)
                    .font(SottoFont.body(size: 11, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                    .lineLimit(1)
                Spacer(minLength: 0)
                if let percent = ModelDownloadRow.percentLabel(download.fraction) {
                    Text(percent)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                        .monospacedDigit()
                }
                Button(download.isRunning ? "Stop" : "Dismiss") {
                    if download.isRunning {
                        onCancel()
                    } else {
                        onDismiss()
                    }
                }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 11))
                // Stopping is a choice, not an error, so it is never coral.
                .foregroundStyle(SottoColor.amber)
                .accessibilityLabel(
                    download.isRunning ? "Stop downloading \(download.tag)" : "Dismiss \(download.tag) download"
                )
            }
            progressBar
            Text(ModelDownloadRow.statusLine(download))
                .font(SottoFont.body(size: 10))
                .foregroundStyle(SottoColor.slate)
                .lineLimit(1)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(SottoColor.surface1)
    }

    /// A truly indeterminate bar while the backend reports no byte counts (the
    /// manifest, verify, and write phases all do), rather than a determinate one
    /// parked at zero, which would read as a download that has not started.
    @ViewBuilder private var progressBar: some View {
        if let value = ModelDownloadRow.barValue(download) {
            ProgressView(value: value, total: 1)
                .progressViewStyle(.linear)
                .tint(ModelDownloadRow.tint(download.state))
                .accessibilityLabel("Downloading \(download.tag)")
                .accessibilityValue(ModelDownloadRow.percentLabel(value) ?? "")
        } else {
            ProgressView()
                .progressViewStyle(.linear)
                .tint(ModelDownloadRow.tint(download.state))
                .accessibilityLabel("Downloading \(download.tag)")
                .accessibilityValue(download.status)
        }
    }

    /// How full the bar is, or nil when it should spin instead.
    ///
    /// A finished download reads as full whatever the last layer said: the bytes it
    /// carried describe one layer, not the whole pull, so the last one landing at 87%
    /// would leave a completed download looking stalled. Only a running one may be
    /// indeterminate; a download that ended has stopped moving, and a spinner over it
    /// would claim otherwise.
    ///
    /// - Parameter download: The download to draw.
    /// - Returns: The bar's value in 0...1, or nil for an indeterminate bar.
    static func barValue(_ download: ModelDownload) -> Double? {
        switch download.state {
        case .finished: 1
        case .running: download.fraction
        case .failed, .cancelled: download.fraction ?? 0
        }
    }

    /// The percentage of the current transfer, or nil when none was measured.
    ///
    /// - Parameter fraction: How far along the transfer is, if the backend said.
    /// - Returns: The rendered percentage, or nil.
    static func percentLabel(_ fraction: Double?) -> String? {
        guard let fraction else {
            return nil
        }
        return "\(Int((fraction * 100).rounded()))%"
    }

    /// How the download is going, in words, leading with the end state when it ended.
    static func statusLine(_ download: ModelDownload) -> String {
        switch download.state {
        case .running: download.status
        case .finished: "Downloaded"
        case .failed: "Failed"
        case .cancelled: "Stopped"
        }
    }

    /// The bar color: amber while it works, teal when it lands, coral when it does not.
    static func tint(_ state: ModelDownload.State) -> Color {
        switch state {
        case .running: SottoColor.amber
        case .finished: SottoColor.teal
        case .failed: SottoColor.peach
        case .cancelled: SottoColor.slate
        }
    }
}
