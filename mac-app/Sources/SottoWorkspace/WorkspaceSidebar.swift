// SPDX-License-Identifier: AGPL-3.0-or-later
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
        List(selection: $selection) {
            ForEach(SidebarGroup.allCases) { group in
                Section {
                    ForEach(group.items) { item in
                        Label(item.title, systemImage: item.systemImage)
                            .font(SottoFont.body(size: 13))
                            .tag(item)
                    }
                } header: {
                    Text(group.title)
                        .font(SottoFont.body(size: 11, weight: .semibold))
                        .foregroundStyle(SottoColor.slate)
                }
            }
        }
        .listStyle(.sidebar)
        .tint(SottoColor.teal)
        .scrollContentBackground(.hidden)
        .background(SottoColor.surface0)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            SidebarBrainStatus(health: health)
        }
    }
}

#Preview {
    WorkspaceSidebar(selection: .constant(.services), health: .healthy)
        .frame(width: 220, height: 400)
}
