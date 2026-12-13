// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// The controls the Settings groups are built from: one labeled row per setting, each
/// showing its own validation message.
///
/// Split from `SettingsPane` so neither file is a wall: the pane is the five groups and
/// their order, this is how a single row looks.
extension SettingsPane {
    func toolRow(_ tool: ToolCatalogEntry) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(tool.displayName)
                        .font(SottoFont.body(size: 13))
                        .foregroundStyle(SottoColor.mint)
                    if tool.risk == .high {
                        Text("sensitive")
                            .font(SottoFont.body(size: 10, weight: .semibold))
                            .foregroundStyle(SottoColor.peach)
                    }
                }
                Text(tool.description)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                if let note = model.toolNote(tool.name) {
                    Text(note)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.peach)
                }
            }
            Spacer(minLength: 12)
            Toggle("", isOn: Binding(
                get: { model.isToolEnabled(tool.name) },
                set: { enabled in Task { await model.setTool(tool.name, enabled: enabled) } }
            ))
            .labelsHidden()
            .toggleStyle(.switch)
            .tint(SottoColor.amber)
            .accessibilityLabel(tool.displayName)
        }
    }

    func toggleRow(
        _ title: String,
        help: String,
        isOn: Bool,
        set: @escaping (Bool) -> Void
    ) -> some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Text(help)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
            }
            Spacer(minLength: 12)
            Toggle("", isOn: Binding(get: { isOn }, set: set))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(SottoColor.amber)
                .accessibilityLabel(title)
        }
    }

    func portRow(
        _ title: String,
        field: SettingsField,
        value: Binding<Int>,
        help: String? = nil
    ) -> some View {
        fieldRow(title, field: field, help: help) {
            TextField("", value: value, format: .number.grouping(.never))
                .textFieldStyle(.plain)
                .multilineTextAlignment(.trailing)
                .frame(width: 90)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .padding(6)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous).fill(SottoColor.surface1)
                )
                .accessibilityLabel(title)
        }
    }

    func textRow(
        _ title: String,
        field: SettingsField,
        placeholder: String,
        help: String? = nil,
        value: Binding<String>
    ) -> some View {
        fieldRow(title, field: field, help: help) {
            TextField(placeholder, text: value)
                .textFieldStyle(.plain)
                .frame(width: 240)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .padding(6)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous).fill(SottoColor.surface1)
                )
                .accessibilityLabel(title)
        }
    }

    /// One labeled control, with the field's own validation message under it.
    func fieldRow(
        _ title: String,
        field: SettingsField,
        help: String?,
        @ViewBuilder control: () -> some View
    ) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(title)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Spacer(minLength: 12)
                control()
            }
            if let issue = model.issue(for: field) {
                Text(issue.message)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.peach)
            } else if let help {
                Text(help)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
            }
        }
    }

    func group(
        _ title: String,
        _ blurb: String,
        @ViewBuilder content: () -> some View
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(SottoFont.heading(size: 16))
                    .foregroundStyle(SottoColor.mint)
                    .sottoHeading()
                Text(blurb)
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
            }
            content()
        }
    }
}
