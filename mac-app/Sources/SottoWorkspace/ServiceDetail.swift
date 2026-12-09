// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The detail column for one selected service: its name, live state, controls, and the
/// scrollback of everything it has written to stdout and stderr.
///
/// The supervisor half is presentation only (values in, closures out). The log viewer
/// arrives as a model instead, for the same reason the workspace's other stateful
/// surfaces do: it owns a follow loop and a buffer, and flattening that into a closure
/// wall would only move the state somewhere less honest. Passing nil renders the header
/// and controls with no scrollback, which is what a preview with no supervisor wants.
public struct ServiceDetail: View {
    private let service: PanelService
    private let logs: ServiceLogsModel?
    private let onStart: () -> Void
    private let onStop: () -> Void
    private let onRestart: () -> Void

    /// Creates the detail.
    ///
    /// - Parameters:
    ///   - service: The selected service.
    ///   - logs: The log viewer's model, or nil to omit the scrollback.
    ///   - onStart: Invoked when Start is pressed.
    ///   - onStop: Invoked when Stop is pressed.
    ///   - onRestart: Invoked when Restart is pressed.
    public init(
        service: PanelService,
        logs: ServiceLogsModel? = nil,
        onStart: @escaping () -> Void,
        onStop: @escaping () -> Void,
        onRestart: @escaping () -> Void
    ) {
        self.service = service
        self.logs = logs
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
    }

    /// Autobump holds the service: the supervisor refuses these controls, so they are disabled.
    private var isHeld: Bool {
        service.state == .heldByAutobump
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .bottom, spacing: 12) {
                    LevelMeter(state: service.state, barCount: 6, cpuPercent: service.telemetry?.cpuPercent)
                        .frame(width: 40, height: 26)
                    Text(service.name)
                        .font(SottoFont.heading(size: 22))
                        .foregroundStyle(SottoColor.mint)
                        .sottoHeading()
                }
                Text(service.state.label)
                    .font(SottoFont.body(size: 13, weight: .medium))
                    .foregroundStyle(MeterAppearance(for: service.state).color)
            }
            HStack(spacing: 8) {
                Button("Start", systemImage: "play.fill", action: onStart)
                    .disabled(service.state == .running || service.state == .starting || isHeld)
                Button("Stop", systemImage: "stop.fill", action: onStop)
                    .disabled(service.state == .stopped || isHeld)
                Button("Restart", systemImage: "arrow.clockwise", action: onRestart)
                    .disabled(isHeld)
            }
            .buttonStyle(.bordered)
            .tint(SottoColor.amber)
            ServiceTelemetryStrip(telemetry: service.telemetry)
            if service.isExternal {
                Text(
                    "Using an instance already running outside sotto, so sotto did not start "
                        + "its own. CPU and memory are not shown because sotto does not manage "
                        + "this process."
                )
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.teal)
                .multilineTextAlignment(.leading)
                .frame(maxWidth: 440, alignment: .leading)
            }
            EngineNote(status: service.engine)
            Text(ServiceGuide.summary(forID: service.id))
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.mint)
                .multilineTextAlignment(.leading)
                .frame(maxWidth: 440, alignment: .leading)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            if let logs {
                ServiceLogPanel(model: logs)
            } else {
                Spacer()
            }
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
