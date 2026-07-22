// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The persistent brain-status pinned to the sidebar footer: the master waveform plus the
/// aggregate health title. The through-line tying the window back to the menu-bar icon.
public struct SidebarBrainStatus: View {
    private let health: SupervisorHealth

    /// Creates the footer.
    ///
    /// - Parameter health: The aggregate fleet health.
    public init(health: SupervisorHealth) {
        self.health = health
    }

    public var body: some View {
        let presentation = HealthPresentation(for: health)
        HStack(spacing: 8) {
            WaveformGlyph(health: health, barCount: 5)
                .frame(width: 26, height: 16)
                .accessibilityHidden(true)
            Text(presentation.title)
                .font(SottoFont.body(size: 11, weight: .medium))
                .foregroundStyle(presentation.accent)
            Spacer()
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(SottoColor.surface0)
        .overlay(alignment: .top) {
            Rectangle().fill(SottoColor.slateDim.opacity(0.4)).frame(height: 1)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Brain status, \(presentation.title)")
    }
}

#Preview {
    SidebarBrainStatus(health: .healthy).frame(width: 200)
}
