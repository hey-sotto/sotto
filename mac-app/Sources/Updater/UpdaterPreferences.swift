// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The three things the updater remembers between launches.
public protocol UpdaterPreferences: AnyObject, Sendable {
    /// Whether Sotto checks the feed on its own.
    var checksAutomatically: Bool { get set }
    /// When the feed was last checked, or nil.
    var lastCheck: Date? { get set }
    /// The version the user chose to skip, or nil.
    var skippedVersion: AppVersion? { get set }
}

/// `UpdaterPreferences` over `UserDefaults`.
///
/// Automatic checks default to on. The appliance is a single-user machine the owner is
/// not going to babysit, and a stale build carrying a fixed bug is the worse failure
/// mode; the check is one HTTPS GET of a static file to a host the owner configured at
/// package time, it carries no identifiers, and the Settings surface says so next to
/// the switch that turns it off.
public final class UserDefaultsUpdaterPreferences: UpdaterPreferences, @unchecked Sendable {
    private enum Key {
        static let checksAutomatically = "updater.checksAutomatically"
        static let lastCheck = "updater.lastCheck"
        static let skippedVersion = "updater.skippedVersion"
    }

    private let defaults: UserDefaults

    /// Creates the store.
    ///
    /// Arguments:
    ///     defaults: The defaults database, `.standard` in the app.
    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public var checksAutomatically: Bool {
        get { defaults.object(forKey: Key.checksAutomatically) as? Bool ?? true }
        set { defaults.set(newValue, forKey: Key.checksAutomatically) }
    }

    public var lastCheck: Date? {
        get { defaults.object(forKey: Key.lastCheck) as? Date }
        set { defaults.set(newValue, forKey: Key.lastCheck) }
    }

    public var skippedVersion: AppVersion? {
        get { (defaults.string(forKey: Key.skippedVersion)).flatMap(AppVersion.init) }
        set { defaults.set(newValue?.description, forKey: Key.skippedVersion) }
    }
}

/// An in-memory `UpdaterPreferences`, for previews and tests.
public final class InMemoryUpdaterPreferences: UpdaterPreferences, @unchecked Sendable {
    public var checksAutomatically: Bool
    public var lastCheck: Date?
    public var skippedVersion: AppVersion?

    /// Creates the store.
    ///
    /// Arguments:
    ///     checksAutomatically: Whether automatic checks are on.
    ///     lastCheck: The last check, or nil.
    ///     skippedVersion: The skipped version, or nil.
    public init(
        checksAutomatically: Bool = true,
        lastCheck: Date? = nil,
        skippedVersion: AppVersion? = nil
    ) {
        self.checksAutomatically = checksAutomatically
        self.lastCheck = lastCheck
        self.skippedVersion = skippedVersion
    }
}
