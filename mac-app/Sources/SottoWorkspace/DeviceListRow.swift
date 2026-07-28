// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import SottoDesign
import SwiftUI
import TransportClient

/// One row of the device list: the name the human gave it, then the two facts that
/// answer "should this still be paired": what it is, and when it last used this Mac.
struct DeviceListRow: View {
    let device: TrustedDevice
    let isSelected: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(device.label)
                .font(SottoFont.body(size: 12, weight: isSelected ? .semibold : .regular))
                .foregroundStyle(SottoColor.mint)
                .lineLimit(1)
            HStack(spacing: 6) {
                Circle()
                    .fill(DeviceListRow.seenTint(device.lastSeen))
                    .frame(width: 6, height: 6)
                Text(DeviceListRow.lastSeenLabel(device.lastSeen))
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slate)
                    .lineLimit(1)
                Text("·")
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slateDim)
                Text(DeviceListRow.roleLabel(device.role))
                    .font(SottoFont.body(size: 10))
                    .foregroundStyle(SottoColor.slate)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// How long ago the device last connected, or that it never has.
    ///
    /// Relative rather than absolute because the question this line answers is "is
    /// this thing still in use", and "3 months ago" answers it at a glance where a
    /// date does not.
    ///
    /// - Parameters:
    ///   - lastSeen: Unix seconds of the last admitted connection, if any.
    ///   - now: The instant to measure against. Injected so the label is a pure
    ///     function under test.
    /// - Returns: One line, always non-empty.
    static func lastSeenLabel(_ lastSeen: Int?, now: Date = Date()) -> String {
        guard let lastSeen else {
            return "Never connected"
        }
        let seen = Date(timeIntervalSince1970: TimeInterval(lastSeen))
        // Anything inside the last minute is "just now". A stamp slightly in the
        // future (an NTP step, a restored backup) lands here too, rather than reading
        // as a connection that has not happened yet.
        guard now.timeIntervalSince(seen) >= 60 else {
            return "Seen just now"
        }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .full
        // Pinned to English, like every other string on this pane. The phrase is
        // spliced into an English sentence, so a localized one would produce a
        // half-translated line rather than a translated surface.
        formatter.locale = Locale(identifier: "en_US")
        return "Seen \(formatter.localizedString(for: seen, relativeTo: now))"
    }

    /// The dot beside the last-seen line: warm for a device in use, dim otherwise.
    static func seenTint(_ lastSeen: Int?, now: Date = Date()) -> Color {
        guard let lastSeen else {
            return SottoColor.slateDim
        }
        let age = now.timeIntervalSince1970 - TimeInterval(lastSeen)
        // A week: long enough to cover a phone left at home over a trip, short enough
        // that a device genuinely out of use stops looking current.
        return age < 7 * 24 * 60 * 60 ? SottoColor.teal : SottoColor.slateDim
    }

    /// The peer's role, named for what the device is rather than for how it dials.
    ///
    /// `dialer` and `listener` are transport vocabulary (transport.md section 5.1);
    /// this pane is read by someone who owns a phone. An unrecognized role is passed
    /// through rather than guessed at, so a future role is visible instead of hidden.
    static func roleLabel(_ role: String) -> String {
        switch role {
        case "dialer": "Phone"
        case "listener": "Mac"
        default: role
        }
    }
}
