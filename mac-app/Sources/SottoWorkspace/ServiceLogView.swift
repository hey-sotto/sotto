// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import AppKit
import SottoDesign
import Supervisor
import SwiftUI

/// The scrollback for one service: its captured lines, newest at the bottom.
///
/// Presentation only. Lines arrive as values and both controls are closures, so this
/// previews with no supervisor and no child process.
struct ServiceLogView: View {
    let lines: [ServiceLogLine]
    let onClear: () -> Void
    let onExport: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            if lines.isEmpty {
                emptyState
            } else {
                scrollback
            }
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Text("Output")
                .font(SottoFont.body(size: 13, weight: .semibold))
                .foregroundStyle(SottoColor.mint)
            Text(lines.isEmpty ? "" : "\(lines.count) lines")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            Spacer()
            Button("Save as…", systemImage: "square.and.arrow.down", action: onExport)
                .disabled(lines.isEmpty)
            Button("Clear", systemImage: "eraser", action: onClear)
                .disabled(lines.isEmpty)
        }
        .buttonStyle(.bordered)
        .controlSize(.small)
        .tint(SottoColor.amber)
    }

    private var emptyState: some View {
        Text("Nothing captured yet. Output appears here once this service is running.")
            .font(SottoFont.body(size: 12))
            .foregroundStyle(SottoColor.slate)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var scrollback: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 1) {
                    ForEach(lines) { line in
                        row(line).id(line.id)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(SottoColor.surface1)
            )
            // Follow the tail: a log viewer that does not track the newest line is a log
            // viewer the operator has to keep dragging while the thing they are debugging
            // scrolls past.
            .onAppear { scrollToNewest(proxy) }
            .onChange(of: lines.last?.id) { _, _ in scrollToNewest(proxy) }
        }
    }

    private func row(_ line: ServiceLogLine) -> some View {
        let appearance = LogStreamAppearance(for: line.stream)
        return HStack(alignment: .top, spacing: 8) {
            Text(ServiceLogStore.timestamp(line.timestamp))
                .foregroundStyle(SottoColor.slateDim)
            Text(line.text)
                .foregroundStyle(appearance.color)
                .textSelection(.enabled)
            Spacer(minLength: 0)
        }
        // A text style rather than a fixed 11pt: `.system(size:)` has no Dynamic Type ramp, and
        // a log a user cannot enlarge is the one place that hurts most. Subheadline is the
        // 11pt rung on macOS (footnote is 10pt), so this keeps the size it had.
        .font(.system(.subheadline, design: .monospaced))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(line.stream.rawValue): \(line.text)")
    }

    private func scrollToNewest(_ proxy: ScrollViewProxy) {
        guard let newest = lines.last?.id else {
            return
        }
        proxy.scrollTo(newest, anchor: .bottom)
    }
}

/// The log viewer bound to its model: renders the captured lines and runs the save panel.
///
/// The stateful half of the Services detail. It starts the follow loop while it is on
/// screen and stops it when it leaves, so a supervisor sitting in the background is not
/// polling a buffer nobody is looking at.
struct ServiceLogPanel: View {
    @ObservedObject var model: ServiceLogsModel

    var body: some View {
        ServiceLogView(
            lines: model.lines,
            onClear: model.clear,
            onExport: save
        )
        .onAppear { model.startFollowing() }
        .onDisappear { model.stopFollowing() }
    }

    /// Writes the shown service's log wherever the operator points the save panel.
    ///
    /// The text is snapshotted before the panel opens: the follow loop keeps appending
    /// while the sheet is up, and saving a different log than the one on screen would be
    /// a small lie in the one place an operator is trying to capture evidence.
    private func save() {
        let text = model.exportText()
        guard !text.isEmpty else {
            return
        }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = model.exportFilename
        panel.allowedContentTypes = [.plainText]
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else {
            return
        }
        // Best effort: a failed save is the operator's disk, not something to crash or
        // nag about, and the log is still on screen and still on disk.
        try? text.write(to: url, atomically: true, encoding: .utf8)
    }
}

#Preview {
    ServiceLogView(
        lines: [
            ServiceLogLine(
                id: 0, service: .orchestrator, stream: .stdout,
                timestamp: Date(timeIntervalSince1970: 1_700_000_000),
                text: "Uvicorn running on http://127.0.0.1:8000"
            ),
            ServiceLogLine(
                id: 1, service: .orchestrator, stream: .stderr,
                timestamp: Date(timeIntervalSince1970: 1_700_000_001),
                text: "peer rejected: unknown endpoint id"
            ),
        ],
        onClear: {}, onExport: {}
    )
    .padding(24)
    .frame(width: 620, height: 300)
    .background(SottoColor.surface0)
}
