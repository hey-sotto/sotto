// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// A calm, branded empty state for a section whose real surface is not built yet.
///
/// Not "coming soon" chrome: a symbol, a Fraunces title, and one line naming the surface,
/// centered on the deep-teal canvas, so an unbuilt section still reads as SOTTO.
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

#Preview("Chats") {
    SectionPlaceholder(
        systemImage: "bubble.left.and.bubble.right",
        title: "Chats",
        blurb: "Your conversations with Sotto will live here."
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
