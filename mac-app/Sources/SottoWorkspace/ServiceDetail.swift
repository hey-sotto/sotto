// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The detail column for one selected service: its name, live state, controls, and a note
/// that richer logs and health history are coming to this view in a later pass.
public struct ServiceDetail: View {
    private let service: PanelService
    private let onStart: () -> Void
    private let onStop: () -> Void
    private let onRestart: () -> Void

    /// Creates the detail.
    ///
    /// - Parameters:
    ///   - service: The selected service.
    ///   - onStart: Invoked when Start is pressed.
    ///   - onStop: Invoked when Stop is pressed.
    ///   - onRestart: Invoked when Restart is pressed.
    public init(
        service: PanelService,
        onStart: @escaping () -> Void,
        onStop: @escaping () -> Void,
        onRestart: @escaping () -> Void
    ) {
        self.service = service
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .bottom, spacing: 12) {
                    LevelMeter(state: service.state, barCount: 6)
                        .frame(width: 40, height: 26)
                    Text(service.name)
                        .font(SottoFont.heading(size: 22))
                        .foregroundStyle(SottoColor.mint)
                }
                Text(service.state.label)
                    .font(SottoFont.body(size: 13, weight: .medium))
                    .foregroundStyle(MeterAppearance(for: service.state).color)
            }
            HStack(spacing: 8) {
                Button("Start", systemImage: "play.fill", action: onStart)
                    .disabled(service.state == .running || service.state == .starting)
                Button("Stop", systemImage: "stop.fill", action: onStop)
                    .disabled(service.state == .stopped)
                Button("Restart", systemImage: "arrow.clockwise", action: onRestart)
            }
            .buttonStyle(.bordered)
            .tint(SottoColor.amber)
            Text(ServiceGuide.summary(forID: service.id))
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.mint)
                .multilineTextAlignment(.leading)
                .frame(maxWidth: 440, alignment: .leading)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            Text("Logs and health history are coming to this view.")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Spacer()
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(SottoColor.surface0)
    }
}

#Preview {
    ServiceDetail(
        service: PanelService(id: "ollama", name: "Model engine (Ollama)", state: .running),
        onStart: {}, onStop: {}, onRestart: {}
    )
    .frame(width: 520, height: 400)
}
