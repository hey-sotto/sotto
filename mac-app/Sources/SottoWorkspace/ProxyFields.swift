// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The observability-proxy switch and its two fields, shared by Settings and the first run
/// so the two cannot drift.
///
/// Off by default. The URL and key appear only while the switch is on. Switching it off
/// keeps what was typed (so a round trip loses nothing) but applies none of it. The key is
/// secure text.
struct ProxyFields: View {
    let isOn: Bool
    let setOn: (Bool) -> Void
    @Binding var url: String
    @Binding var apiKey: String
    /// The URL field's validation message, or nil.
    let urlIssue: String?

    static let explanation = "Off sends model traffic straight to the engine. "
        + "A URL and key you typed are kept while this is off, and not used."
    static let title = "Route model traffic through an observability proxy"

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 2) {
                    // The switch below carries this title as its label; reading it twice helps no one.
                    Text(Self.title)
                        .font(SottoFont.body(size: 13))
                        .foregroundStyle(SottoColor.mint)
                        .accessibilityHidden(true)
                    Text(Self.explanation)
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.slate)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityHidden(true)
                }
                Spacer(minLength: 12)
                Toggle("", isOn: Binding(get: { isOn }, set: setOn))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .tint(SottoColor.amber)
                    .accessibilityLabel(Self.title)
                    .accessibilityHint(Self.explanation)
                    .accessibilityValue(isOn ? "On" : "Off")
            }
            if isOn {
                field("Proxy URL") {
                    TextField("http://127.0.0.1:3000", text: $url)
                        .accessibilityLabel("Proxy URL")
                }
                if let urlIssue {
                    Label(urlIssue, systemImage: "exclamationmark.triangle.fill")
                        .font(SottoFont.body(size: 11))
                        .foregroundStyle(SottoColor.peach)
                        .fixedSize(horizontal: false, vertical: true)
                }
                field("Proxy API key") {
                    SecureField("none", text: $apiKey)
                        .accessibilityLabel("Proxy API key")
                }
            }
        }
    }

    private func field(_ title: String, @ViewBuilder control: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .accessibilityHidden(true)
            control()
                .textFieldStyle(.plain)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .padding(6)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous).fill(SottoColor.surface1)
                )
        }
    }
}
