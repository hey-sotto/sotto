// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// One row of a chat list: the title (or a calm stand-in) over when it was last
/// active, with an optional detail (the project a pinned chat is in) and an optional
/// tag (shared or private, in a project's chat list).
struct ChatListRow: View {
    let chat: Chat
    let isSelected: Bool
    var detail: String?
    var tag: String?

    var body: some View {
        HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(ChatListRow.displayTitle(chat))
                    .font(SottoFont.body(size: 13, weight: isSelected ? .semibold : .regular))
                    .foregroundStyle(SottoColor.mint)
                    .lineLimit(1)
                Text(ChatListRow.subtitle(chat, detail: detail))
                    .font(SottoFont.body(size: 11))
                    .foregroundStyle(SottoColor.slate)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
            if let tag {
                Text(tag)
                    .font(SottoFont.body(size: 10, weight: .semibold))
                    .foregroundStyle(chat.shared ? SottoColor.teal : SottoColor.slate)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(
                        Capsule().stroke(chat.shared ? SottoColor.teal : SottoColor.slateDim, lineWidth: 1)
                    )
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The line under the title: when the chat was last active, after its project
    /// when it has one to name.
    static func subtitle(_ chat: Chat, detail: String?) -> String {
        let when = timestamp(chat.lastActivityAt)
        guard let detail, !detail.isEmpty else {
            return when
        }
        return "\(detail), \(when)"
    }

    /// The title to show. An untitled chat is not blank: the server titles a chat
    /// after its first turn, so a brand new one would otherwise render as an empty row.
    static func displayTitle(_ chat: Chat) -> String {
        guard let title = chat.title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return "Untitled chat"
        }
        return title
    }

    /// Renders a unix-seconds time as a short local date and time.
    static func timestamp(_ seconds: Double) -> String {
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: Date(timeIntervalSince1970: seconds))
    }
}
