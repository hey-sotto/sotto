// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The first-run "Choose a model" step.
///
/// Reading order: what Sotto recommends and whether it is here, the download if one is
/// needed, any other model already on this Mac, then the proxy switch. State is never
/// colour alone: each row carries an icon and words, and coral is only for a real error.
struct ModelStepView: View {
    @ObservedObject var choice: ModelChoiceModel
    @ObservedObject var settings: SettingsModel
    /// Tells the walkthrough why Continue must hold (a proxy it would drop), or nil.
    let onBlockerChange: (String?) -> Void
    @State private var announcer = DownloadAnnouncer()

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            content
            if let message = choice.errorMessage {
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let hint = choice.continueHint {
                Text(hint)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if choice.brainIsRunning {
                note(
                    "arrow.triangle.2.circlepath",
                    "Sotto's brain is already running. A model you choose here applies after the model "
                        + "engine and brain restart. Restart them from Services."
                )
            }
            HStack {
                Button("Check again") { Task { await choice.load() } }
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.amber)
            }
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            ProxyFields(
                isOn: settings.draft.routeThroughProxy,
                setOn: settings.setRouteThroughProxy,
                url: $settings.draft.ollamaHostOverride,
                apiKey: $settings.draft.ollamaApiKey,
                urlIssue: settings.proxyBlockingIssue
            )
            if settings.proxyBlockingIssue != nil {
                Text("Continue is held until the proxy URL is complete, or the switch is turned off.")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        // The one place the step reads the engine: appearing, and "Check again".
        .task { await choice.load() }
        .onChange(of: settings.proxyBlockingIssue, initial: true) { _, issue in onBlockerChange(issue) }
        .onChange(of: choice.download) { _, download in announce(download) }
        .onChange(of: choice.stoppedTag) { _, tag in
            if let tag {
                AccessibilityNotification.Announcement(DownloadAnnouncer.stopped(tag)).post()
            }
        }
        .onChange(of: choice.errorMessage) { _, _ in announce(choice.download) }
        // Saved on leaving the step, like the launch toggles. Only the proxy fields are
        // written: the Settings pane behind this sheet may hold an edit nobody saved.
        .onDisappear {
            onBlockerChange(nil)
            Task { await settings.saveProxyPreferences() }
        }
    }

    /// Says milestones and the outcome of a download aloud, which a bar and a label cannot.
    private func announce(_ download: ModelDownload?) {
        if let words = announcer.next(for: download, errorMessage: choice.errorMessage, now: Date()) {
            AccessibilityNotification.Announcement(words).post()
        }
    }

    @ViewBuilder private var content: some View {
        if !choice.hasLoaded {
            Text("Checking the model engine...")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
        } else if choice.isEngineUnknown {
            note(
                "questionmark.circle",
                "The model engine is not answering yet, so its models could not be listed. "
                    + "You can continue. Pick a model in Models once Sotto is running."
            )
        } else {
            recommendedBlock
            if let download = choice.download {
                ModelDownloadRow(
                    download: download,
                    onCancel: choice.cancelDownload,
                    onDismiss: choice.dismissDownload
                )
            }
            installedList
        }
    }

    @ViewBuilder private var recommendedBlock: some View {
        if let recommended = choice.recommended {
            if choice.recommendedIsPulled {
                note(
                    "checkmark.circle.fill",
                    "\(recommended) is recommended and already on this Mac.",
                    tint: SottoColor.teal
                )
            } else if choice.download?.isRunning != true, choice.download?.state != .finished {
                VStack(alignment: .leading, spacing: 8) {
                    note("arrow.down.circle", "\(recommended) is recommended and not on this Mac yet.")
                    Button("Download \(recommended)", action: choice.startDownload)
                        .buttonStyle(.borderedProminent)
                        .tint(SottoColor.amber)
                        .disabled(!choice.needsDownload)
                    Text("It is a large file, so this can take a while. Nothing downloads until you press the button.")
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        } else {
            note("questionmark.circle", "This build has no recommended model. Pick one that is on this Mac.")
        }
    }

    @ViewBuilder private var installedList: some View {
        let tags = choice.installed ?? []
        if tags.isEmpty {
            if choice.recommended == nil {
                note("tray", "No models are on this Mac yet. Pull one with Ollama, then choose Check again.")
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                Text("On this Mac")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                    .sottoHeading()
                ForEach(tags, id: \.self) { tag in
                    row(for: tag)
                }
            }
        }
    }

    private func row(for tag: String) -> some View {
        let selected = choice.selection == tag
        return Button { choice.select(tag) } label: {
            HStack(spacing: 10) {
                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(selected ? SottoColor.amber : SottoColor.slate)
                    .frame(width: 18)
                Text(tag)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                if choice.isRecommended(tag) {
                    Text("Recommended")
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(SottoColor.surface1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(choice.isRecommended(tag) ? "\(tag), recommended" : tag)
        .accessibilityAddTraits(selected ? [.isSelected, .isButton] : .isButton)
    }

    private func note(_ symbol: String, _ text: String, tint: Color = SottoColor.slate) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .frame(width: 18)
            Text(text)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}
