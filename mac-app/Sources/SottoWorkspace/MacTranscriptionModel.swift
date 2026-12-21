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
    /// Names the install `installTask` holds, so a finished call never clears a newer one's handle.
    private var installID = 0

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
    /// waits for it to return (the phase reads `.stopping`) so a later enable never shares its
    /// partial file.
    public func disable() async {
        // Held for the whole call: enabling is refused in this phase, so nothing starts the
        // recognizer or an install while the stop is in flight.
        phase = .stopping
        if let task = installTask {
            let id = installID
            task.cancel()
            _ = await task.result
            clearInstall(id)
        }
        preferences.isEnabled = false
        await supervisor.stopRecognizer()
        phase = .off
    }

    /// Turns it off and deletes the model, only after the recognizer has stopped.
    public func removeModel() async {
        await disable()
        installer.remove()
    }

    /// At launch: start the service when it is on and the model is there. Never downloads.
    public func resume() async {
        guard preferences.isEnabled else { return }
        guard installer.isInstalled else {
            preferences.isEnabled = false
            return
        }
        await supervisor.startRecognizer()
        phase = .active
    }

    private func clearInstall(_ id: Int) {
        if installID == id {
            installTask = nil
        }
    }

    private func enable() async {
        // One install at a time: a cancelled one may still be unwinding and holds the partial file.
        guard installTask == nil, phase != .stopping else { return }
        if !installer.isInstalled {
            phase = .installing(.downloading(nil))
            let task = Task { [installer] in
                try await installer.install { [weak self] progress in
                    Task { @MainActor in
                        guard let self, case .installing = self.phase else { return }
                        self.phase = .installing(progress)
                    }
                }
            }
            installID += 1
            let id = installID
            installTask = task
            defer { clearInstall(id) }
            do {
                try await task.value
                if task.isCancelled {
                    phase = .off
                    return
                }
            } catch is CancellationError {
                phase = .off
                return
            } catch {
                preferences.isEnabled = false
                phase = .failed(Self.message(for: error))
                return
            }
        }
        preferences.isEnabled = true
        await supervisor.startRecognizer()
        phase = .active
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
