// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// A compact service row for the middle column: the live meter, the name, and the state.
/// Controls live in the detail column, so the row stays glanceable and selectable.
public struct ServiceListRow: View {
    private let service: PanelService
    private let isSelected: Bool

    /// Creates a row.
    ///
    /// - Parameters:
    ///   - service: The service to render.
    ///   - isSelected: Whether the row is the selected one, which makes its name heavier.
    public init(service: PanelService, isSelected: Bool) {
        self.service = service
        self.isSelected = isSelected
    }

    public var body: some View {
        HStack(spacing: 10) {
            LevelMeter(state: service.state, cpuPercent: service.telemetry?.cpuPercent)
            Text(service.name)
                .font(SottoFont.body(size: 13, weight: isSelected ? .semibold : .regular))
                .foregroundStyle(SottoColor.mint)
            Spacer(minLength: 8)
            Text(service.state.label)
                .font(SottoFont.body(size: 11, weight: .medium))
                .foregroundStyle(MeterAppearance(for: service.state).color)
        }
        .padding(.vertical, 3)
        .tag(service.id)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(service.name), \(service.state.label)")
    }
}

#Preview {
    List {
        ServiceListRow(
            service: PanelService(id: "ollama", name: "Model engine (Ollama)", state: .running),
            isSelected: true
        )
        ServiceListRow(
            service: PanelService(id: "kokoro", name: "Text to speech (Kokoro)", state: .stopped),
            isSelected: false
        )
    }
    .frame(width: 260, height: 200)
}
