// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The open conversation: user and assistant bubbles, with stored system and tool
/// lines shown as compact muted rows.
///
/// It scrolls to the bottom as the reply grows, so a streaming turn stays in view
/// without the user chasing it.
struct ChatTranscriptView: View {
    let entries: [TranscriptEntry]

    /// The anchor the view scrolls to; a zero-height spacer under the last entry, so
    /// "the bottom" stays reachable no matter how tall the final bubble is.
    private static let bottomAnchor = "transcript-bottom"

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    ForEach(entries) { entry in
                        line(entry)
                    }
                    Color.clear
                        .frame(height: 1)
                        .id(Self.bottomAnchor)
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 20)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .onAppear {
                // Opening a chat lands at its newest message, not its oldest: the
                // transcript is read forward (data-and-rest.md 4.7), so without this a
                // long conversation opens at the top and the user scrolls to catch up.
                // `onChange` cannot cover it, since the first render is not a change.
                proxy.scrollTo(Self.bottomAnchor, anchor: .bottom)
            }
            .onChange(of: scrollKey) { _, _ in
                withAnimation(.easeOut(duration: 0.12)) {
                    proxy.scrollTo(Self.bottomAnchor, anchor: .bottom)
                }
            }
        }
        .background(SottoColor.surface0)
    }

    /// What "the transcript grew" means for scrolling: a new line, or more text on
    /// the last one. Watching the count alone would freeze mid-reply.
    private var scrollKey: String {
        "\(entries.count):\(entries.last?.text.count ?? 0)"
    }

    @ViewBuilder private func line(_ entry: TranscriptEntry) -> some View {
        if entry.author.isConversational {
            bubble(entry)
        } else {
            aside(entry)
        }
    }

    private func bubble(_ entry: TranscriptEntry) -> some View {
        let isUser = entry.author == .user
        return HStack {
            if isUser {
                Spacer(minLength: 60)
            }
            VStack(alignment: .leading, spacing: 6) {
                Text(entry.text)
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.mint)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                if entry.isStreaming {
                    StreamingDots()
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(isUser ? SottoColor.surface3 : SottoColor.surface1)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(isUser ? SottoColor.amber.opacity(0.35) : SottoColor.slateDim, lineWidth: 1)
            )
            if !isUser {
                Spacer(minLength: 60)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(entry.author.label): \(entry.text)")
    }

    private func aside(_ entry: TranscriptEntry) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(entry.author.label.uppercased())
                .font(SottoFont.body(size: 10, weight: .semibold))
                .foregroundStyle(SottoColor.slateDim)
                .frame(width: 52, alignment: .leading)
            Text(entry.text)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(entry.author.label): \(entry.text)")
    }
}

/// The three-dot "still generating" tell under a streaming reply.
struct StreamingDots: View {
    @State private var lit = 0

    var body: some View {
        HStack(spacing: 4) {
            ForEach(0 ..< 3, id: \.self) { index in
                Circle()
                    .fill(SottoColor.amber.opacity(index == lit ? 0.9 : 0.25))
                    .frame(width: 5, height: 5)
            }
        }
        .task {
            // A plain timed cycle rather than an animation modifier: three discrete
            // states read as "working" without pulling in a repeating animation that
            // keeps running after the reply settles.
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(320))
                lit = (lit + 1) % 3
            }
        }
        .accessibilityHidden(true)
    }
}

#Preview {
    ChatTranscriptView(entries: [
        TranscriptEntry(id: "1", author: .user, text: "What's left before the launch?"),
        TranscriptEntry(id: "2", author: .tool, text: "list_calendar ok"),
        TranscriptEntry(
            id: "3",
            author: .assistant,
            text: "Three open items: copy review, the pricing page, and final QA.",
            isStreaming: true
        ),
    ])
    .frame(width: 640, height: 420)
    .preferredColorScheme(.dark)
}
