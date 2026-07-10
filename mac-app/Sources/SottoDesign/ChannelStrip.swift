// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Supervisor
import SwiftUI

/// One service row in the panel: a live meter, the service name, its state caption, and
/// hover-revealed controls.
///
/// The row holds no supervisor logic; Start, Stop, and Restart are injected closures the
/// panel wires to `SupervisorModel`. Controls stay real `Button`s (not tap gestures) so
/// VoiceOver and keyboard focus work.
public struct ChannelStrip: View {
    private let name: String
    private let state: ServiceState
    private let onStart: () -> Void
    private let onStop: () -> Void
    private let onRestart: () -> Void
    @State private var isHovered = false

    /// Creates a channel strip.
    ///
    /// - Parameters:
    ///   - name: The service's display name.
    ///   - state: Its lifecycle state.
    ///   - onStart: Invoked when Start is pressed.
    ///   - onStop: Invoked when Stop is pressed.
    ///   - onRestart: Invoked when Restart is pressed.
    public init(
        name: String,
        state: ServiceState,
        onStart: @escaping () -> Void,
        onStop: @escaping () -> Void,
        onRestart: @escaping () -> Void
    ) {
        self.name = name
        self.state = state
        self.onStart = onStart
        self.onStop = onStop
        self.onRestart = onRestart
    }

    public var body: some View {
        HStack(spacing: 10) {
            LevelMeter(state: state)
            VStack(alignment: .leading, spacing: 1) {
                Text(name)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                Text(state.label)
                    .font(SottoFont.body(size: 11, weight: .medium))
                    .foregroundStyle(MeterAppearance(for: state).color)
            }
            Spacer(minLength: 8)
            if isHovered {
                controls
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isHovered ? SottoColor.surface2 : Color.clear)
        )
        .contentShape(Rectangle())
        .onHover { isHovered = $0 }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(name), \(state.label)")
    }

    private var controls: some View {
        HStack(spacing: 4) {
            Button("Start", systemImage: "play.fill", action: onStart)
                .disabled(state == .running || state == .starting)
            Button("Stop", systemImage: "stop.fill", action: onStop)
                .disabled(state == .stopped)
            Button("Restart", systemImage: "arrow.clockwise", action: onRestart)
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.borderless)
        .foregroundStyle(SottoColor.teal)
        .font(.system(size: 11))
    }
}

#Preview {
    VStack(spacing: 0) {
        ChannelStrip(name: "Model engine (Ollama)", state: .running, onStart: {}, onStop: {}, onRestart: {})
        ChannelStrip(name: "Speech to text (Parakeet)", state: .starting, onStart: {}, onStop: {}, onRestart: {})
        ChannelStrip(name: "Text to speech (Kokoro)", state: .stopped, onStart: {}, onStop: {}, onRestart: {})
    }
    .frame(width: 300)
    .padding()
    .background(SottoColor.surface0)
}
