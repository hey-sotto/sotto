// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import AppKit
import Foundation
import OrchestratorClient
import SottoDesign
import SwiftUI

/// A project's notes from one source chat, as the Projects pane lists them.
///
/// The same rules as the phone's `groupNotes`: one group per source chat, carrying the
/// chat's title, how many notes it wrote, and when its newest one was written.
public struct NoteGroup: Sendable, Equatable, Identifiable {
    /// The source chat, or nil for the notes with no source chat.
    public let chatID: String?
    /// The source chat's title, or nil when it has none (or there is no chat).
    public let chatTitle: String?
    /// How many notes the group holds.
    public let count: Int
    /// Unix seconds of the group's newest note.
    public let latest: Double
    /// The group's notes, newest first.
    public let notes: [ProjectNote]

    /// The source chat id, or a fixed key for the group with no source chat. A chat id
    /// is a UUID, so it can never collide with that key.
    public var id: String {
        chatID ?? "no-source-chat"
    }
}

/// Groups notes by their source chat.
///
/// Groups are ordered by their newest note, newest first, and the notes in a group are
/// newest first too. Ties fall back to the id, so the order is stable across reads.
///
/// - Parameter notes: The notes, in any order.
/// - Returns: One group per source chat.
public func groupNotes(_ notes: [ProjectNote]) -> [NoteGroup] {
    let byChat = Dictionary(grouping: notes, by: \.chatID)
    let groups = byChat.map { chatID, members in
        let ordered = members.sorted { lhs, rhs in
            lhs.createdAt != rhs.createdAt ? lhs.createdAt > rhs.createdAt : lhs.id > rhs.id
        }
        return NoteGroup(
            chatID: chatID,
            chatTitle: ordered.lazy.compactMap(\.chatTitle).first,
            count: ordered.count,
            latest: ordered.first?.createdAt ?? 0,
            notes: ordered
        )
    }
    return groups.sorted { lhs, rhs in
        lhs.latest != rhs.latest ? lhs.latest > rhs.latest : lhs.id > rhs.id
    }
}

/// The geometry of a note row: a teal dot centered on the first line of the note.
///
/// The row aligns its dot and its text to the top, and pads the dot down by half the
/// difference between the text's line height and the dot's size, so the dot sits on the
/// middle of the first line however many lines the note wraps to. The row scales its
/// point size with Dynamic Type (`@ScaledMetric`) and renders the text in exactly the
/// font measured here, so the dot follows the text at every size.
@MainActor
enum NoteRowMetrics {
    /// The note text's point size at the default text size.
    static let bodySize: CGFloat = 12
    /// The text style the note's size scales with, the one `SottoFont` puts 12 pt on.
    static let textStyle: Font.TextStyle = SottoFont.textStyle(forSize: bodySize)
    /// The dot's diameter.
    static let dotSize: CGFloat = 6

    /// Measured line heights, by point size, so a render does not lay out a font again.
    private static var lineHeights: [CGFloat: CGFloat] = [:]

    /// The padding above the dot that centers it on a line of `lineHeight`.
    nonisolated static func dotTopPadding(lineHeight: CGFloat, dotSize: CGFloat) -> CGFloat {
        max(0, (lineHeight - dotSize) / 2)
    }

    /// The font a note renders in at an already scaled point size: the bundled Hanken
    /// Grotesk at that fixed size, so SwiftUI does not scale it a second time.
    static func font(size: CGFloat) -> Font {
        .custom(SottoFont.sans, fixedSize: size)
    }

    /// The height of one laid-out line of the note font at a point size.
    ///
    /// Read from the same font the text renders in (the bundled Hanken Grotesk, or the
    /// system font when it is not registered), the way the text system lays it out, and
    /// cached per size.
    static func lineHeight(forBodySize size: CGFloat) -> CGFloat {
        if let cached = lineHeights[size] {
            return cached
        }
        let font = NSFont(name: SottoFont.sans, size: size) ?? NSFont.systemFont(ofSize: size)
        let height = NSLayoutManager().defaultLineHeight(for: font)
        lineHeights[size] = height
        return height
    }

    /// How many sizes have been measured, for a test to see the cache work.
    static var measuredSizes: Int {
        lineHeights.count
    }
}
