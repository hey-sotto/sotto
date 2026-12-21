// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// The owner's saved choices about Mac transcription.
public protocol MacTranscriptionPreferences: AnyObject, Sendable {
    /// Whether Mac transcription is on. Off by default.
    var isEnabled: Bool { get set }
    /// Whether the owner has read the first-run notice.
    var noticeAcknowledged: Bool { get set }
}

/// `UserDefaults`-backed preferences.
public final class UserDefaultsMacTranscriptionPreferences: MacTranscriptionPreferences, @unchecked Sendable {
    private let defaults: UserDefaults
    private static let enabledKey = "macTranscriptionEnabled"
    private static let noticeKey = "macTranscriptionNoticeAcknowledged"

    /// Creates the preferences over a defaults database.
    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public var isEnabled: Bool {
        get { defaults.bool(forKey: Self.enabledKey) }
        set { defaults.set(newValue, forKey: Self.enabledKey) }
    }

    public var noticeAcknowledged: Bool {
        get { defaults.bool(forKey: Self.noticeKey) }
        set { defaults.set(newValue, forKey: Self.noticeKey) }
    }
}

/// What the model needs from the installer. `RecognizerModelInstaller` is the real one.
public protocol RecognizerInstalling: Sendable {
    /// Whether the model is on disk.
    var isInstalled: Bool { get }
    /// Downloads, verifies and unpacks the model.
    func install(progress: @Sendable (RecognizerInstallProgress) -> Void) async throws
    /// Deletes the model.
    func remove()
}

extension RecognizerModelInstaller: RecognizerInstalling {}

/// Starts and stops the recognizer service.
public protocol RecognizerSupervising: Sendable {
    /// Adds the service to the fleet and starts it.
    func startRecognizer() async
    /// Stops it and takes it out of the fleet.
    func stopRecognizer() async
}

/// The opt-in switch for Mac transcription: the notice, the model download, and the service.
///
/// Off by default. Turning it on shows the first-run notice, downloads the model once (hash
/// checked before it is unpacked), then starts the service. Turning it off stops the service and
/// keeps the model, so turning it back on is instant. A launch never downloads on its own.
@MainActor
public final class MacTranscriptionModel: ObservableObject {
    /// Where the switch is.
    public enum Phase: Equatable, Sendable {
        case off
        /// The first-run notice is showing, waiting for the owner.
        case confirming
        case installing(RecognizerInstallProgress)
        /// A cancel was asked for and the install has not returned yet (a running unpack stops
        /// at its next step). Nothing can be turned on until it has.
        case stopping
        case active
        /// The install did not finish. The text says why in plain words.
        case failed(String)
    }

    /// The first-run notice.
    public let notice =
        "Audio from a paired phone is transcribed on this Mac. It is held in memory only, never saved "
            + "to disk, and discarded when the text is ready. Turning this on downloads a speech model "
            + "(about 480 MB) once."

    @Published public private(set) var phase: Phase = .off

    private let preferences: MacTranscriptionPreferences
    private let installer: RecognizerInstalling
    private let supervisor: RecognizerSupervising
    private var installTask: Task<Void, Error>?
    /// The current enable's handle on `startRecognizer()`, so a `disable()` awaits the start and
    /// its stop always follows the start.
    private var startTask: Task<Void, Never>?
    /// Names the install `installTask` holds, so a finished call never clears a newer one's handle.
    private var installID = 0
    /// Bumped by every operation that drives the service (`enable`, `disable`, `resume`). A call
    /// that resumes after an `await` only writes state while this still names its own generation,
    /// so a stale continuation left behind by a newer operation never touches state.
    private var operation = 0
    /// Set synchronously at the start of `disable()` (so `removeModel()`, which awaits it, sets it
    /// too) and cleared only by the owning `disable()` at the very end. While it is set, `disable()`
    /// owns the model: `enable()` continuations never write `phase`, `isEnabled` or `installTask`.
    private var isDisabling = false

    /// Creates the model.
    public init(
        preferences: MacTranscriptionPreferences,
        installer: RecognizerInstalling,
        supervisor: RecognizerSupervising
    ) {
        self.preferences = preferences
        self.installer = installer
        self.supervisor = supervisor
    }

    /// Whether the switch reads as on, including while it is getting there.
    public var isOn: Bool {
        switch phase {
        case .active, .installing: true
        case .off, .confirming, .failed, .stopping: false
        }
    }

    /// The owner flipped the switch on. Shows the notice first, once.
    public func requestEnable() async {
        guard phase != .stopping else { return }
        if preferences.noticeAcknowledged {
            await enable()
        } else {
            phase = .confirming
        }
    }

    /// The owner accepted the notice.
    public func confirmEnable() async {
        preferences.noticeAcknowledged = true
        await enable()
    }

    /// The owner dismissed the notice.
    public func cancelEnable() {
        phase = .off
    }

    /// Tries again after a failure.
    public func retry() async {
        await enable()
    }

    /// Stops a running install. The partial file stays, so the next enable resumes. The phase
    /// reads `.stopping` until the install has returned.
    public func cancelInstall() {
        guard let task = installTask, case .installing = phase else { return }
        phase = .stopping
        task.cancel()
    }

    /// Turns it off. The service stops; the model stays. A running install is cancelled, and this
    /// waits for it (and any start in flight) to return, so the stop always follows the start and a
    /// later enable never shares the partial file. `disable()` is the exclusive owner of the model
    /// from here until it writes `.off`: the phase reads `.stopping` throughout and enabling is
    /// refused, so no `enable()` continuation and no new request can start the recognizer.
    public func disable() async {
        operation += 1
        let generation = operation
        // Set before the first await so a request that interleaves is refused, and the owning
        // enable()'s continuation sees it and leaves state alone.
        isDisabling = true
        phase = .stopping
        if let task = installTask {
            task.cancel()
            _ = await task.result
        }
        installTask = nil
        // Await a start in flight so the stop below runs after it, never races it.
        if let start = startTask {
            await start.value
        }
        startTask = nil
        preferences.isEnabled = false
        await supervisor.stopRecognizer()
        // Only the latest disable finalizes; an older one that a newer operation overtook stops here.
        guard operation == generation else { return }
        isDisabling = false
        phase = .off
    }

    /// Turns it off and deletes the model, only after the recognizer has stopped. `disable()` runs
    /// to completion first, and there is no suspension between it and the delete, so the model is
    /// never removed while the recognizer could be running.
    public func removeModel() async {
        await disable()
        installer.remove()
    }

    /// At launch: start the service when it is on and the model is there. Never downloads.
    public func resume() async {
        guard preferences.isEnabled, phase != .stopping, !isDisabling else { return }
        guard installer.isInstalled else {
            preferences.isEnabled = false
            return
        }
        operation += 1
        let generation = operation
        let start = Task { await supervisor.startRecognizer() }
        startTask = start
        await start.value
        guard operation == generation, !isDisabling else { return }
        startTask = nil
        phase = .active
    }

    private func enable() async {
        // One install at a time: a cancelled one may still be unwinding and holds the partial file.
        // Refused while a stop (cancel or disable) is in flight.
        guard installTask == nil, phase != .stopping, !isDisabling else { return }
        operation += 1
        let generation = operation
        if !installer.isInstalled {
            phase = .installing(.downloading(nil))
            let task = Task { [installer] in
                try await installer.install { [weak self] progress in
                    Task { @MainActor in
                        guard let self, self.operation == generation, case .installing = self.phase
                        else { return }
                        self.phase = .installing(progress)
                    }
                }
            }
            installID += 1
            let id = installID
            installTask = task
            let result = await task.result
            // A newer operation (always a disable, since enabling is refused meanwhile) took over:
            // leave the task handle and all state to it.
            guard operation == generation, !isDisabling else { return }
            clearInstall(id)
            switch result {
            case .success:
                if task.isCancelled {
                    phase = .off
                    return
                }
            case let .failure(error):
                if error is CancellationError {
                    phase = .off
                    return
                }
                preferences.isEnabled = false
                phase = .failed(Self.message(for: error))
                return
            }
        }
        preferences.isEnabled = true
        let start = Task { await supervisor.startRecognizer() }
        startTask = start
        await start.value
        // A disable that arrived while the start was in flight awaited this same task and owns the
        // stop; do not claim `.active` or clear its handle.
        guard operation == generation, !isDisabling else { return }
        startTask = nil
        phase = .active
    }

    private func clearInstall(_ id: Int) {
        if installID == id {
            installTask = nil
        }
    }

    private static func message(for error: Error) -> String {
        switch error as? RecognizerInstallError {
        case .offline:
            "No connection. Connect this Mac to the internet and try again."
        case .checksumMismatch:
            "The download did not match its expected checksum, so it was deleted. Try again."
        case .extractFailed, .incomplete:
            "The model could not be unpacked. Try again."
        case .insufficientSpace:
            "Not enough free disk space. The model needs about 1.2 GB free. Free some space and try again."
        case .oversizedDownload:
            "The download was larger than expected, so it was stopped and deleted. Try again later."
        case .downloadFailed, nil:
            "The download did not finish. Try again."
        }
    }
}
