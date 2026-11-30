// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The six screens of the guided first run.
///
/// Split from `OnboardingView` so the chrome (header, footer, the Continue rule) and the
/// content of each step read as two separate things.
extension OnboardingView {
    @ViewBuilder var stepBody: some View {
        switch onboarding.step {
        case .welcome: welcomeStep
        case .dependencies: dependenciesStep
        case .model: modelStep
        case .launch: launchStep
        case .pairing: pairingStep
        case .ready: readyStep
        }
    }

    var welcomeStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            bullet(
                "lock.shield",
                "Nothing leaves this Mac",
                "Audio is transcribed, acted on, and discarded. No third-party model ever sees it."
            )
            bullet(
                "iphone",
                "Your phone is the microphone",
                "It dials this Mac directly by public key over an encrypted link."
            )
            bullet(
                "bolt.horizontal",
                "You own the whole path",
                "Every service in the chain runs here, under your control."
            )
        }
    }

    var dependenciesStep: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let report = onboarding.report {
                ForEach(report.checks) { check in
                    dependencyRow(check)
                }
                if !report.blocking.isEmpty {
                    Text(
                        "Install what is missing, then check again. "
                            + "You can also continue and come back to this later."
                    )
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                Text("Checking this Mac...")
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
            }
            HStack(spacing: 12) {
                Button("Check again") {
                    Task { await onboarding.refresh() }
                }
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.amber)
                .disabled(onboarding.isChecking)
                if onboarding.report?.blocking.isEmpty == false, !onboarding.canAdvance {
                    Button("Continue anyway", action: onboarding.continueAnyway)
                        .buttonStyle(.plain)
                        .font(SottoFont.body(size: 12))
                        .foregroundStyle(SottoColor.slate)
                }
            }
            .padding(.top, 4)
        }
    }

    func dependencyRow(_ check: DependencyCheck) -> some View {
        // The note sits outside the combined row element so its button stays reachable
        // by VoiceOver.
        VStack(alignment: .leading, spacing: 8) {
            dependencySummary(check)
            EngineNote(status: check.engine)
                .padding(.leading, 28)
        }
    }

    private func dependencySummary(_ check: DependencyCheck) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol(for: check.status))
                .foregroundStyle(tint(for: check.status))
                .font(.system(size: 14))
                .frame(width: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text(check.title)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Text(check.id.blurb)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                Text(check.status == .satisfied ? check.detail : "\(check.detail) \(check.remedy)")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(check.status == .missing ? SottoColor.peach : SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder var modelStep: some View {
        if let choice = onboarding.choice {
            ModelStepView(
                choice: choice, settings: settings,
                onBlockerChange: { onboarding.modelStepBlocker = $0 }
            )
        } else {
            Text("The model engine is not available in this build.")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
        }
    }

    var launchStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            settingToggle(
                "Start Sotto when I log in",
                isOn: settings.draft.startAtLogin,
                set: settings.setStartAtLogin
            )
            settingToggle(
                "Open the main window at launch",
                isOn: settings.draft.openWindowAtLaunch,
                set: settings.setOpenWindowAtLaunch
            )
            Text("Both are in Settings later, and neither affects what Sotto records: it records nothing.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .fixedSize(horizontal: false, vertical: true)
        }
        // Saving here rather than on Done keeps the choice even if the sheet is closed
        // from the corner. Only these two toggles are written: the Settings pane behind
        // this sheet may hold an edit nobody pressed Save on.
        .onDisappear { Task { await settings.saveLaunchPreferences() } }
    }

    var pairingStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            bullet(
                "qrcode",
                "Scan once",
                "Your phone reads a QR ticket that names this Mac's public key."
            )
            bullet(
                "checkmark.shield",
                "Compare the words",
                "Both screens show the same short phrase. Matching phrases mean nobody is in the middle."
            )
            Button("Pair a device", action: onPair)
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
            Text("You can pair later from the Devices section.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
        }
    }

    var readyStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            bullet("play.circle", "Start the services", "Services shows each one, what it costs, and its log.")
            bullet("bubble.left.and.bubble.right", "Say something", "Chats talks to the same brain your phone does.")
            if let report = onboarding.report, !report.blocking.isEmpty {
                Text("Still missing: \(report.blocking.map(\.title).joined(separator: ", ")).")
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
