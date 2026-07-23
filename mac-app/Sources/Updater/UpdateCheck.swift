// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Which release, if any, the running app should be offered.
///
/// Pure selection over an already-parsed feed, so the policy (never downgrade, never
/// offer a build this Mac cannot launch, honor a skipped version) is testable without a
/// network, a bundle, or a clock.
public enum UpdateCheck {
    /// The release to offer, or nil when the app is already current.
    ///
    /// Picks the highest version that is newer than the running one, runs on this macOS,
    /// and is not the version the user chose to skip. Skipping hides exactly that
    /// version: a later release still surfaces, which is what "skip this one" means.
    ///
    /// Arguments:
    ///     items: The releases from the feed, in any order.
    ///     currentVersion: The running app's version.
    ///     systemVersion: The running macOS version.
    ///     skipping: The version the user skipped, or nil.
    ///
    /// Returns: The release to offer, or nil.
    public static func candidate(
        in items: [AppcastItem],
        currentVersion: AppVersion,
        systemVersion: AppVersion,
        skipping: AppVersion?
    ) -> AppcastItem? {
        items
            .filter { $0.version > currentVersion }
            .filter { $0.runs(on: systemVersion) }
            .filter { $0.version != skipping }
            .max { $0.version < $1.version }
    }
}
