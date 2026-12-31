// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The compose box under the transcript: a growing text field plus Send, which turns
/// into Stop while a turn streams.
///
/// Return sends; Shift-Return inserts a newline, which is what a multiline field on
/// macOS does by default once `onSubmit` claims the plain Return.
struct ChatComposer: View {
    @Binding var draft: String
    let isStreaming: Bool
    let canSend: Bool
    let onSend: () -> Void
    let onStop: () -> Void

    var body: some View {
        HStack(alignment: .bottom, spacing: 10) {
            TextField("Message sotto", text: $draft, axis: .vertical)
                .textFieldStyle(.plain)
                .font(SottoFont.body(size: 13))
                .foregroundStyle(SottoColor.mint)
                .lineLimit(1 ... 8)
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(SottoColor.surface1)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .stroke(SottoColor.slateDim, lineWidth: 1)
                )
                .onSubmit(onSend)
                .accessibilityLabel("Message sotto")
            button
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 14)
        .background(SottoColor.surface0)
    }

    @ViewBuilder private var button: some View {
        if isStreaming {
            Button(action: onStop) {
                Label("Stop", systemImage: "stop.fill").sottoOnPeachLabel()
            }
            .labelStyle(.iconOnly)
            .buttonStyle(.borderedProminent)
            .tint(SottoColor.peach)
            .controlSize(.large)
        } else {
            Button("Send", systemImage: "arrow.up", action: onSend)
                .labelStyle(.iconOnly)
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .controlSize(.large)
                .disabled(!canSend)
        }
    }
}

#Preview {
    VStack(spacing: 0) {
        ChatComposer(
            draft: .constant("What's left before the launch?"),
            isStreaming: false,
            canSend: true,
            onSend: {},
            onStop: {}
        )
        ChatComposer(draft: .constant(""), isStreaming: true, canSend: false, onSend: {}, onStop: {})
    }
    .frame(width: 620)
    .preferredColorScheme(.dark)
}
