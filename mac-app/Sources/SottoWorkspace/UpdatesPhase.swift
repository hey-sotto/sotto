// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Updater

/// What the Updates surface is doing right now.
///
/// The download fraction rides on `UpdatesModel.downloadProgress` rather than in the
/// phase, so a redraw per percent does not churn the whole enum through equality checks.
public enum UpdatesPhase: Sendable, Equatable {
    /// Nothing has been checked yet this launch.
    case idle
    /// A check is in flight.
    case checking
    /// The feed had nothing newer to offer.
    case upToDate
    /// A newer release is available, not yet downloaded.
    case available(AppcastItem)
    /// The release is downloading.
    case downloading(AppcastItem)
    /// The release is downloaded and its signature verified.
    case readyToInstall(AppcastItem)
    /// The swap is being handed to the installer.
    case installing(AppcastItem)
    /// The last attempt failed, in words safe to show.
    case failed(String)
}
