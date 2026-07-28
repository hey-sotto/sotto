// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// A destination in the workspace sidebar.
///
/// The metadata (title, symbol, group) lives here so the sidebar and the detail router
/// read one source of truth. `allCases` is in display order.
public enum SidebarItem: String, CaseIterable, Identifiable, Hashable {
    case chats
    case projects
    case memory
    case models
    case services
    case devices
    case settings

    public var id: String {
        rawValue
    }

    /// The row label (shown in the sidebar).
    public var title: String {
        switch self {
        case .chats: "Chats"
        case .projects: "Projects"
        case .memory: "Memory"
        case .models: "Models"
        case .services: "Services"
        case .devices: "Devices"
        case .settings: "Settings"
        }
    }

    /// The SF Symbol for the row.
    public var systemImage: String {
        switch self {
        case .chats: "bubble.left.and.bubble.right"
        case .projects: "folder"
        case .memory: "brain"
        case .models: "cpu"
        case .services: "square.stack.3d.up"
        case .devices: "iphone"
        case .settings: "gearshape"
        }
    }

    /// Which sidebar group the item belongs to.
    public var group: SidebarGroup {
        switch self {
        case .chats, .projects, .memory: .sotto
        // Models is a SYSTEM destination: it is about what the brain runs on, next to
        // the services that serve it, rather than about the content it holds.
        case .models, .services, .devices, .settings: .system
        }
    }
}

/// A labeled group of sidebar items.
public enum SidebarGroup: String, CaseIterable, Identifiable {
    /// The assistant content group.
    case sotto
    /// The supervisor/system group.
    case system

    public var id: String {
        rawValue
    }

    /// The (uppercase, editorial) section header.
    public var title: String {
        switch self {
        case .sotto: "SOTTO"
        case .system: "SYSTEM"
        }
    }

    /// The items in this group, in display order.
    public var items: [SidebarItem] {
        SidebarItem.allCases.filter { $0.group == self }
    }
}
