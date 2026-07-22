// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// One row of the chat list: the title (or a calm stand-in) over when it started.
struct ChatListRow: View {
    let chat: Chat
    let isSelected: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(ChatListRow.displayTitle(chat))
                .font(SottoFont.body(size: 13, weight: isSelected ? .semibold : .regular))
                .foregroundStyle(SottoColor.mint)
                .lineLimit(1)
            Text(ChatListRow.timestamp(chat.createdAt))
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The title to show. An untitled chat is not blank: the server titles a chat
    /// after its first turn, so a brand new one would otherwise render as an empty row.
    static func displayTitle(_ chat: Chat) -> String {
        guard let title = chat.title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return "Untitled chat"
        }
        return title
    }

    /// Renders `created_at` (unix seconds) as a short local date and time.
    static func timestamp(_ createdAt: Double) -> String {
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: Date(timeIntervalSince1970: createdAt))
    }
}
