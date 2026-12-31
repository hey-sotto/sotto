// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// A calm, branded empty state for a section whose real surface is not built yet.
///
/// Not "coming soon" chrome: a symbol, a Fraunces title, and one line naming the surface,
/// centered on the deep-teal canvas, so an unbuilt section still reads as sotto.
public struct SectionPlaceholder: View {
    private let systemImage: String
    private let title: String
    private let blurb: String
    private let action: (title: String, run: () -> Void)?

    /// Creates a placeholder.
    ///
    /// - Parameters:
    ///   - systemImage: The section's SF Symbol.
    ///   - title: The section title (Fraunces).
    ///   - blurb: One line describing the surface.
    ///   - action: An optional labeled button (e.g. Devices' "Pair a device").
    public init(
        systemImage: String,
        title: String,
        blurb: String,
        action: (title: String, run: () -> Void)? = nil
    ) {
        self.systemImage = systemImage
        self.title = title
        self.blurb = blurb
        self.action = action
    }

    public var body: some View {
        VStack(spacing: 14) {
            Image(systemName: systemImage)
                .font(.system(size: 40))
                .foregroundStyle(SottoColor.slateDim)
                .accessibilityHidden(true)
            Text(title)
                .font(SottoFont.heading(size: 24))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Text(blurb)
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.slate)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 320)
            if let action {
                Button(action.title, action: action.run)
                    .buttonStyle(.borderedProminent)
                    .tint(SottoColor.amber)
                    .padding(.top, 4)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(SottoColor.surface0)
    }
}

public extension SectionPlaceholder {
    /// The placeholder for a sidebar section whose real surface is not built yet.
    ///
    /// Lives here rather than in `WorkspaceWindow` so the window file stays about layout
    /// and routing, and every unbuilt section's wording sits in one place.
    ///
    /// - Parameters:
    ///   - item: The section being shown.
    ///   - onPair: Opens the pairing window, offered as Devices' one action.
    @ViewBuilder
    static func forSection(_ item: SidebarItem, onPair: @escaping () -> Void) -> some View {
        switch item {
        case .services:
            EmptyView()
        case .devices:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: "Pair your phone to talk to this Mac.",
                action: (title: "Pair a device", run: onPair)
            )
        default:
            SectionPlaceholder(
                systemImage: item.systemImage,
                title: item.title,
                blurb: blurb(for: item)
            )
        }
    }

    /// The one line describing an unbuilt section.
    private static func blurb(for item: SidebarItem) -> String {
        switch item {
        case .chats:
            "Your conversations with sotto will live here."
        case .projects:
            "Group related chats and context into projects."
        case .memory:
            "What sotto remembers across conversations."
        case .models:
            "Which model the brain runs, and what else is installed."
        case .settings:
            "Ports, tools, and permissions."
        case .devices, .services:
            ""
        }
    }
}

#Preview("Chats") {
    SectionPlaceholder(
        systemImage: "bubble.left.and.bubble.right",
        title: "Chats",
        blurb: "Your conversations with sotto will live here."
    )
    .frame(width: 520, height: 400)
}

#Preview("Devices with action") {
    SectionPlaceholder(
        systemImage: "iphone",
        title: "Devices",
        blurb: "Pair your phone to talk to this Mac.",
        action: (title: "Pair a device", run: {})
    )
    .frame(width: 520, height: 400)
}
