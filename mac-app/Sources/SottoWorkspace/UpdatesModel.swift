// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import Updater

/// The view model behind the Updates group in Settings: whether this build checks for
/// releases, what the last check found, and the download and swap when the user takes one.
///
/// Nothing here is automatic beyond a once-a-day check the user can turn off, and no
/// step past the check happens without a click: Sotto downloads a release when asked
/// and installs it when asked. That is deliberate for an appliance whose whole promise
/// is that it does not act on its own, and it is also why the model, not the service,
/// owns the "skip this version" memory and the launch-check interval.
///
/// A build with no feed configured (a local `make package`, or a fork that publishes
/// nowhere) gets a nil service: `isConfigured` is false, every action is a no-op, and
/// the surface says so rather than pretending to check.
@MainActor
public final class UpdatesModel: ObservableObject {
    /// What the surface is doing.
    @Published public private(set) var phase: UpdatesPhase = .idle
    /// The current download's fraction, from 0 to 1.
    @Published public private(set) var downloadProgress: Double = 0
    /// When the feed was last read successfully, or nil.
    @Published public private(set) var lastCheck: Date?
    /// Whether Sotto checks the feed on its own.
    @Published public private(set) var checksAutomatically: Bool

    /// The running app's version, as text, for the surface to show.
    public let currentVersion: String

    private let service: UpdateService?
    private let preferences: UpdaterPreferences
    private let now: () -> Date
    private let quit: () -> Void
    /// The verified image on disk, once downloaded.
    private var downloadedImage: URL?

    /// How long a launch check waits after the last successful one.
    public static let checkInterval: TimeInterval = 24 * 60 * 60

    /// Creates the model.
    ///
    /// Arguments:
    ///     service: The update service, or nil when this build has no feed.
    ///     preferences: Where the switch, the last check, and the skip are remembered.
    ///     currentVersion: The running app's version, as text.
    ///     now: The current time; injected so the daily cadence is testable.
    ///     quit: Terminates the app, which is what lets the swap helper run.
    public init(
        service: UpdateService?,
        preferences: UpdaterPreferences,
        currentVersion: String,
        now: @escaping () -> Date = Date.init,
        quit: @escaping () -> Void
    ) {
        self.service = service
        self.preferences = preferences
        self.currentVersion = currentVersion
        self.now = now
        self.quit = quit
        checksAutomatically = preferences.checksAutomatically
        lastCheck = preferences.lastCheck
    }

    /// Whether this build knows where to look for releases.
    public var isConfigured: Bool {
        service != nil
    }

    /// The release on offer, from the check that found it until it is taken or skipped.
    ///
    /// Kept beside the phase rather than only inside it: a failed download must still
    /// know which release to retry, and the phase at that point is `.failed`.
    @Published public private(set) var availableUpdate: AppcastItem?

    /// Whether an action is in flight, so the surface can disable its buttons.
    public var isBusy: Bool {
        switch phase {
        case .checking, .downloading, .installing:
            true
        case .idle, .upToDate, .available, .readyToInstall, .failed:
            false
        }
    }

    /// Whether the downloaded release is verified and waiting to be installed.
    public var isReadyToInstall: Bool {
        if case .readyToInstall = phase {
            return true
        }
        return false
    }

    // MARK: - Checking

    /// Checks the feed once per day, and only when the user left automatic checks on.
    public func checkOnLaunch() async {
        guard checksAutomatically else {
            return
        }
        if let last = preferences.lastCheck, now().timeIntervalSince(last) < Self.checkInterval {
            return
        }
        await check()
    }

    /// Wakes every `interval` for as long as the app runs and checks when a day has
    /// passed, so an appliance nobody opens the window on still hears about a release.
    ///
    /// The window's own lifetime is the wrong clock here: the workspace can be closed for
    /// days while Sotto keeps supervising services. Time and sleeping are injected so the
    /// cadence is asserted in the unit gate rather than waited out.
    ///
    /// Arguments:
    ///     interval: How long to sleep between wake-ups.
    ///     iterations: How many wake-ups to run, or nil to run until cancelled.
    ///     sleep: Sleeps for a number of seconds.
    public func runAutomaticChecks(
        interval: TimeInterval = 3600,
        iterations: Int? = nil,
        sleep: (TimeInterval) async throws -> Void = { try await Task.sleep(nanoseconds: UInt64($0 * 1e9)) }
    ) async {
        guard isConfigured else {
            return
        }
        var remaining = iterations
        while remaining.map({ $0 > 0 }) ?? true, !Task.isCancelled {
            await checkOnLaunch()
            remaining = remaining.map { $0 - 1 }
            do {
                try await sleep(interval)
            } catch {
                return
            }
        }
    }

    /// Reads the feed and offers whatever it finds.
    public func check() async {
        guard let service else {
            return
        }
        phase = .checking
        do {
            let candidate = try await service.check(skipping: preferences.skippedVersion)
            // Only a check that actually reached the feed resets the daily timer; a
            // failed one should be retried at the next launch, not in 24 hours.
            let checkedAt = now()
            preferences.lastCheck = checkedAt
            lastCheck = checkedAt
            availableUpdate = candidate
            downloadedImage = nil
            phase = candidate.map(UpdatesPhase.available) ?? .upToDate
        } catch {
            phase = .failed(Self.message(for: error))
        }
    }

    // MARK: - Taking an update

    /// Downloads the offered release and verifies it.
    ///
    /// Safe to call again after a failure: the offer outlives the failed attempt, which
    /// is what makes "Try again" one button rather than another round trip to the feed.
    public func download() async {
        guard let service, let item = availableUpdate, !isBusy, !isReadyToInstall else {
            return
        }
        phase = .downloading(item)
        downloadProgress = 0
        do {
            let file = try await service.download(item) { [weak self] fraction in
                Task { @MainActor [weak self] in
                    self?.downloadProgress = min(1, max(0, fraction))
                }
            }
            downloadedImage = file
            downloadProgress = 1
            phase = .readyToInstall(item)
        } catch {
            downloadedImage = nil
            phase = .failed(Self.message(for: error))
        }
    }

    /// Installs the downloaded release and quits so the swap can happen.
    public func install() async {
        guard let service, case let .readyToInstall(item) = phase, let image = downloadedImage else {
            return
        }
        phase = .installing(item)
        do {
            try await service.install(image)
            // The helper is now waiting on this process; quitting is what releases the
            // bundle it is about to replace.
            quit()
        } catch {
            phase = .failed(Self.message(for: error))
        }
    }

    /// Stops offering this version. A later release still surfaces.
    public func skip() {
        guard let item = availableUpdate else {
            return
        }
        preferences.skippedVersion = item.version
        availableUpdate = nil
        downloadedImage = nil
        phase = .upToDate
    }

    /// Turns automatic checks on or off, writing the choice through.
    ///
    /// Arguments:
    ///     enabled: Whether Sotto checks the feed on its own.
    public func setChecksAutomatically(_ enabled: Bool) {
        checksAutomatically = enabled
        preferences.checksAutomatically = enabled
    }

    // MARK: - Helpers

    /// An error in words a user can act on.
    private static func message(for error: Error) -> String {
        switch error {
        case UpdateError.signatureMismatch:
            "The download's signature did not match. It was discarded."
        case UpdateError.lengthMismatch:
            "The download was not the size the release says it is. It was discarded."
        case UpdateError.cannotStage:
            "The download could not be saved to this Mac."
        case InstallError.identityMismatch, InstallError.noApplicationInImage:
            "The downloaded image does not contain Sotto."
        case InstallError.notSigned:
            "The downloaded app is not correctly signed."
        case InstallError.attachFailed:
            "The downloaded image could not be opened."
        case InstallError.copyFailed, InstallError.launchFailed:
            "Sotto could not replace itself. Install the download by hand."
        case AppcastError.malformedXML:
            "The update feed could not be read."
        default:
            (error as? URLError)?.localizedDescription ?? error.localizedDescription
        }
    }
}
