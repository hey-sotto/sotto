// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import Supervisor
import SwiftUI

/// The non-blocking amber note about the model engine's version, with a button to the
/// pinned release page.
///
/// Renders nothing when there is nothing to say (a match, an unreadable version, or a
/// build with no pin). Amber, never coral: a different engine still runs, so this is
/// advice, not an error. The icon carries the meaning too, so colour is not the only cue.
struct EngineNote: View {
    let status: EngineStatus?

    @Environment(\.openURL) private var openURL

    var body: some View {
        if let status, let note = status.note {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "info.circle.fill")
                        .foregroundStyle(SottoColor.amber)
                        .accessibilityHidden(true)
                    Text(note)
                        .font(SottoFont.body(size: 12))
                        .foregroundStyle(SottoColor.amberTint)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("Model engine version notice. \(note)")
                if let guide = status.guide {
                    Button(guide.label, systemImage: "arrow.up.right.square") {
                        openURL(guide.url)
                    }
                    .buttonStyle(.bordered)
                    .tint(SottoColor.amber)
                    .font(SottoFont.body(size: 12))
                    .accessibilityLabel(guide.label)
                    .accessibilityHint("Opens the Ollama release page in your browser.")
                }
            }
            .frame(maxWidth: 440, alignment: .leading)
        }
    }
}

#Preview("Older or newer") {
    EngineNote(status: .differs(running: EngineVersion(text: "9.9.0"), pinned: EngineVersion(text: "9.9.9")))
        .padding()
        .background(SottoColor.surface0)
}

#Preview("Absent") {
    EngineNote(status: .absent(pinned: EngineVersion(text: "9.9.9")))
        .padding()
        .background(SottoColor.surface0)
}
