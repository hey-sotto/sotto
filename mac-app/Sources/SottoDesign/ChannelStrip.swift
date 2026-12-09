// SPDX-License-Identifier: AGPL-3.0-only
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
    @FocusState private var focusedControl: RowControl?

    /// Identifies which control button (if any) currently holds keyboard focus.
    private enum RowControl: Hashable {
        case start, stop, restart
    }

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

    /// Whether the hover-revealed controls should be visible: on pointer hover or when one
    /// of them holds keyboard focus. The controls stay in the view tree at all times so
    /// keyboard and VoiceOver users can always reach them; this only governs their opacity.
    private var controlsVisible: Bool {
        isHovered || focusedControl != nil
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
            .accessibilityElement(children: .combine)
            .accessibilityLabel("\(name), \(state.label)")
            Spacer(minLength: 8)
            controls
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isHovered ? SottoColor.surface2 : Color.clear)
        )
        .contentShape(Rectangle())
        .onHover { isHovered = $0 }
    }

    private var controls: some View {
        HStack(spacing: 4) {
            Button("Start", systemImage: "play.fill", action: onStart)
                .disabled(state == .running || state == .starting || state == .heldByAutobump)
                .focused($focusedControl, equals: .start)
            Button("Stop", systemImage: "stop.fill", action: onStop)
                .disabled(state == .stopped || state == .heldByAutobump)
                .focused($focusedControl, equals: .stop)
            Button("Restart", systemImage: "arrow.clockwise", action: onRestart)
                .disabled(state == .heldByAutobump)
                .focused($focusedControl, equals: .restart)
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.borderless)
        .foregroundStyle(SottoColor.amber)
        .font(.system(size: 11))
        .opacity(controlsVisible ? 1 : 0)
        .animation(.easeInOut(duration: 0.12), value: controlsVisible)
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
