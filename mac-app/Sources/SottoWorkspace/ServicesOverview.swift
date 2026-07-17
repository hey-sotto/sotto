// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The Services detail shown when no service is selected: a plain-language guide to what
/// the user actually needs running, so they are not left guessing.
public struct ServicesOverview: View {
    /// Creates the overview.
    public init() {}

    public var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("What needs to run?")
                    .font(SottoFont.heading(size: 22))
                    .foregroundStyle(SottoColor.mint)
                Text("You do not need everything on at once. Turn on only what you plan to use.")
                    .font(SottoFont.body(size: 13))
                    .foregroundStyle(SottoColor.slate)
            }
            VStack(alignment: .leading, spacing: 12) {
                row(symbol: "keyboard", title: "Type to Sotto", need: "Orchestrator and Model engine.")
                row(symbol: "waveform", title: "Talk to Sotto", need: "Also Speech to text and Text to speech.")
                row(symbol: "iphone", title: "Use your phone", need: "Also Transport.")
            }
            Text("Select a service on the left to start it or see what it does.")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Spacer()
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(SottoColor.surface0)
    }

    private func row(symbol: String, title: String, need: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 14))
                .foregroundStyle(SottoColor.amber)
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(SottoFont.body(size: 13, weight: .semibold))
                    .foregroundStyle(SottoColor.mint)
                Text(need)
                    .font(SottoFont.body(size: 12))
                    .foregroundStyle(SottoColor.slate)
            }
        }
    }
}

#Preview {
    ServicesOverview().frame(width: 560, height: 460)
}
