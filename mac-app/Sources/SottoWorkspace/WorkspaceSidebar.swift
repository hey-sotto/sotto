// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The workspace sidebar: two grouped, selectable sections plus the pinned brain-status.
public struct WorkspaceSidebar: View {
    @Binding private var selection: SidebarItem
    private let health: SupervisorHealth

    /// Creates the sidebar.
    ///
    /// - Parameters:
    ///   - selection: The selected destination.
    ///   - health: The aggregate fleet health for the footer.
    public init(selection: Binding<SidebarItem>, health: SupervisorHealth) {
        _selection = selection
        self.health = health
    }

    public var body: some View {
        List {
            ForEach(SidebarGroup.allCases) { group in
                Section {
                    ForEach(group.items) { item in
                        row(for: item)
                    }
                } header: {
                    Text(group.title)
                        .font(SottoFont.body(size: 11, weight: .semibold))
                        .foregroundStyle(SottoColor.slate)
                        .sottoHeading()
                }
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        .background(SottoColor.surface0)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            // Last, not first: the footer annotates the whole window, and reading it before
            // the destinations would put a status line between the user and the navigation.
            SidebarBrainStatus(health: health)
                .sottoReadingOrder(.status)
        }
    }

    /// One sidebar row as a button, so the selection highlight is the brand amber (macOS
    /// does not tint `List` selection) and the whole row width is clickable.
    private func row(for item: SidebarItem) -> some View {
        let isSelected = selection == item
        return Button {
            selection = item
        } label: {
            Label(item.title, systemImage: item.systemImage)
                .font(SottoFont.body(size: 13, weight: isSelected ? .semibold : .regular))
                .foregroundStyle(isSelected ? SottoColor.amber : SottoColor.mint)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowBackground(
            isSelected ? SottoColor.selectionFill : Color.clear
        )
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
    }
}

#Preview {
    WorkspaceSidebar(selection: .constant(.services), health: .healthy)
        .frame(width: 220, height: 400)
}
