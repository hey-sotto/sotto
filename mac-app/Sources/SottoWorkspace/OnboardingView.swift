// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The guided first run, as a sheet over the workspace window.
///
/// One step at a time, with the dependency check in the middle doing the actual work:
/// it names what is missing and how to fix it rather than failing later as a service
/// that will not start. Everything else the sheet needs is a closure, so it renders
/// with no supervisor and no orchestrator.
public struct OnboardingView: View {
    @ObservedObject var onboarding: OnboardingModel
    @ObservedObject var settings: SettingsModel
    let onPair: () -> Void

    /// Creates the sheet.
    ///
    /// - Parameters:
    ///   - onboarding: The walkthrough's own model.
    ///   - settings: The settings model, whose launch toggles the "Always on" step sets.
    ///   - onPair: Opens the pairing window.
    public init(onboarding: OnboardingModel, settings: SettingsModel, onPair: @escaping () -> Void) {
        self.onboarding = onboarding
        self.settings = settings
        self.onPair = onPair
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            ScrollView {
                stepBody
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            footer
        }
        .frame(width: 560, height: 520)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }

    // MARK: - Chrome

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("sotto")
                .font(SottoFont.wordmark(size: 13))
                .foregroundStyle(SottoColor.amber)
            Text(onboarding.step.title)
                .font(SottoFont.heading(size: 22))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Text(onboarding.step.blurb)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(24)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var footer: some View {
        HStack(spacing: 10) {
            Button("Skip setup", action: onboarding.skip)
                .buttonStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Spacer()
            if onboarding.step != .welcome {
                Button("Back", action: onboarding.back)
                    .buttonStyle(.plain)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
            }
            if onboarding.step == .ready {
                Button("Done", action: onboarding.finish)
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
            } else {
                Button("Continue", action: onboarding.advance)
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                    .disabled(!onboarding.canAdvance)
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 14)
        .background(SottoColor.surface1)
    }

    // MARK: - Pieces

    func settingToggle(_ title: String, isOn: Bool, set: @escaping (Bool) -> Void) -> some View {
        HStack {
            Text(title)
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.mint)
            Spacer()
            Toggle("", isOn: Binding(get: { isOn }, set: set))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(SottoColor.amber)
                .accessibilityLabel(title)
        }
    }

    func bullet(_ symbol: String, _ title: String, _ blurb: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: symbol)
                .font(.system(size: 16))
                .foregroundStyle(SottoColor.amber)
                .frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(SottoFont.body(size: 13, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Text(blurb)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }

    /// Coral-family text is for failures only, so a missing optional row stays slate.
    func tint(forDetailOf check: DependencyCheck) -> Color {
        check.status == .missing && !check.id.isOptional ? SottoColor.peach : SottoColor.slate
    }

    func symbol(for check: DependencyCheck) -> String {
        if check.status == .missing, check.id.isOptional {
            return "circle.dashed"
        }
        return symbol(for: check.status)
    }

    func tint(for check: DependencyCheck) -> Color {
        if check.status == .missing, check.id.isOptional {
            return SottoColor.amber
        }
        return tint(for: check.status)
    }

    func symbol(for status: DependencyStatus) -> String {
        switch status {
        case .satisfied: "checkmark.circle.fill"
        case .missing: "exclamationmark.triangle.fill"
        case .unknown: "questionmark.circle"
        }
    }

    func tint(for status: DependencyStatus) -> Color {
        switch status {
        case .satisfied: SottoColor.teal
        case .missing: SottoColor.peach
        case .unknown: SottoColor.slate
        }
    }
}
