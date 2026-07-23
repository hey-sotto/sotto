// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import SwiftUI

/// The accessibility vocabulary the whole app shares.
///
/// Labels are attached where the content is (see the `.accessibilityLabel` calls throughout the
/// panes); what lives here is the structure VoiceOver needs and a visual design never has to
/// state: which text is a landmark, and which column of a three-column window is read first.
public extension View {
    /// Marks this text as a heading, so VoiceOver's rotor can jump between the sections of a
    /// pane instead of walking every row in it.
    ///
    /// Applied at the pane and detail titles, which the type ramp already distinguishes
    /// visually and which nothing else marks out for a reader.
    func sottoHeading() -> some View {
        accessibilityAddTraits(.isHeader)
    }

    /// Places this view in the window's reading order.
    ///
    /// SwiftUI reads a `NavigationSplitView` in layout order, which is right for a sidebar and
    /// wrong for an inspector or a footer that sits visually beside the content it annotates.
    /// Higher sorts earlier, matching `accessibilitySortPriority`; `SottoReadingOrder` names the
    /// few ranks the window actually uses so call sites do not invent magic numbers.
    ///
    /// - Parameter rank: Where this view falls in the reading order.
    func sottoReadingOrder(_ rank: SottoReadingOrder) -> some View {
        accessibilitySortPriority(rank.rawValue)
    }
}

/// The reading order of the workspace window's regions, highest first.
///
/// Named rather than numeric because the ordering is a decision about how the window is
/// understood (navigate, then choose, then read, then check on the brain), not an arbitrary
/// stack of priorities.
public enum SottoReadingOrder: Double, Sendable {
    /// The sidebar: where in the app you are.
    case navigation = 40
    /// The middle column: which item is selected.
    case list = 30
    /// The detail pane: the selected item itself.
    case detail = 20
    /// Pinned status that annotates the whole window rather than the current pane.
    case status = 10
}
