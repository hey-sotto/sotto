// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI
import Updater

/// The Updates group inside Settings: which version is running, whether Sotto watches
/// for new ones, and the download and install when there is one.
///
/// One release at a time and one button per step. Nothing installs itself: the switch
/// only governs the check, so the most Sotto ever does unattended is read a static file
/// once a day and put a line in this pane.
struct UpdatesSection: View {
    @ObservedObject var model: UpdatesModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            versionRow
            if model.isConfigured {
                automaticRow
                statusRow
            } else {
                Text("This build has no update feed, so it never checks for one. Releases from "
                    + "sotto.doyled-it.com carry a feed and a signing key; a locally packaged build does not.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: - Rows

    private var versionRow: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 2) {
                Text("This Mac runs Sotto \(model.currentVersion)")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                if model.isConfigured {
                    Text(lastCheckText)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                }
            }
            Spacer(minLength: 12)
            if model.isConfigured {
                Button("Check now") {
                    Task { await model.check() }
                }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(model.isBusy ? SottoColor.slate : SottoColor.amber)
                .disabled(model.isBusy)
            }
        }
    }

    private var automaticRow: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Check for updates automatically")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Text("Once a day, Sotto reads the release list over HTTPS. It sends nothing about "
                    + "you or this Mac, and it never installs anything on its own.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 12)
            Toggle("", isOn: Binding(
                get: { model.checksAutomatically },
                set: model.setChecksAutomatically
            ))
            .labelsHidden()
            .toggleStyle(.switch)
            .tint(SottoColor.amber)
            .accessibilityLabel("Check for updates automatically")
        }
    }

    @ViewBuilder private var statusRow: some View {
        switch model.phase {
        case .idle:
            EmptyView()
        case .checking:
            note("Checking for a newer release...")
        case .upToDate:
            note("Sotto is up to date.", tint: SottoColor.teal)
        case let .available(item):
            offer(item, action: "Download", busy: false) {
                Task { await model.download() }
            }
        case let .downloading(item):
            VStack(alignment: .leading, spacing: 6) {
                offer(item, action: "Downloading...", busy: true) {}
                ProgressView(value: model.downloadProgress)
                    .progressViewStyle(.linear)
                    .tint(SottoColor.amber)
                    .accessibilityLabel("Download progress")
            }
        case let .readyToInstall(item):
            offer(item, action: "Install and restart", busy: false) {
                Task { await model.install() }
            }
        case let .installing(item):
            offer(item, action: "Installing...", busy: true) {}
        case let .failed(message):
            VStack(alignment: .leading, spacing: 6) {
                note(message, tint: SottoColor.peach)
                if model.availableUpdate != nil {
                    Button("Try again") {
                        Task { await model.download() }
                    }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.amber)
                }
            }
        }
    }

    /// The offered release: what it is, what it changed, and the one action available.
    private func offer(
        _ item: AppcastItem,
        action: String,
        busy: Bool,
        perform: @escaping () -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Sotto \(item.version.description) is available")
                        .font(SottoFont.body(size: 13))
                        .foregroundStyle(SottoColor.amber)
                    if let summary = item.summary {
                        Text(summary)
                            .font(SottoFont.body(size: 11))
                            .foregroundStyle(SottoColor.slate)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let notes = item.releaseNotesURL {
                        Link("Release notes", destination: notes)
                            .font(SottoFont.body(size: 11))
                            .foregroundStyle(SottoColor.teal)
                    }
                }
                Spacer(minLength: 12)
                Button("Skip this version", action: model.skip)
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
                    .disabled(busy)
                Button(action, action: perform)
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                    .disabled(busy)
            }
        }
    }

    private func note(_ text: String, tint: Color = SottoColor.slate) -> some View {
        Text(text)
            .font(SottoFont.body(size: 11))
            .foregroundStyle(tint)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// When the feed was last read, in words.
    private var lastCheckText: String {
        guard let lastCheck = model.lastCheck else {
            return "Not checked yet."
        }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .full
        return "Last checked \(formatter.localizedString(for: lastCheck, relativeTo: Date()))."
    }
}
