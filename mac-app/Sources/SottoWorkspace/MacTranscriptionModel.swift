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
    /// Adds the service to the fleet and starts it. Returns whether it came up ready.
    func startRecognizer() async -> Bool
    /// Stops it and takes it out of the fleet.
    func stopRecognizer() async
}

/// The opt-in switch for Mac transcription: the notice, the model download, and the service.
///
/// Off by default. Turning it on shows the first-run notice, downloads the model once (hash
/// checked before it is unpacked), then starts the service. Turning it off stops the service and
/// keeps the model, so turning it back on is instant. A launch never downloads on its own.
///
/// Every mutation that drives the service (`enable`, `disable`, `removeModel`, `resume`) is one
/// operation on a serial queue: each runs to completion before the next starts, so no two ever
/// interleave. There is no generation counter and no "disabling" flag to get wrong. The only
/// things that act outside the queue are `cancelInstall()` and the toggle's Cancel: they cancel
/// the operation now running and show `.stopping`, and that operation, seeing cancellation,
/// finishes its own transition.
@MainActor
public final class MacTranscriptionModel: ObservableObject {
    /// Where the switch is.
    public enum Phase: Equatable, Sendable {
        case off
        /// The first-run notice is showing, waiting for the owner.
        case confirming
        case installing(RecognizerInstallProgress)
        /// A cancel was asked for and the operation has not returned yet (a running unpack stops
        /// at its next step, a start runs to the end). Nothing can be turned on until it has.
        case stopping
        /// The model is on disk and the recognizer is being started. Not idle: the toggle is
        /// disabled and reads on, and there is no Cancel (the download is already done).
        case starting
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

    /// One operation queued for the serial consumer, with the continuation that resumes its caller
    /// once the operation has run to completion.
    private struct QueuedOperation {
        let body: @MainActor () async -> Void
        let done: CheckedContinuation<Void, Never>
    }

    /// The in-order queue and its single consumer. Only one operation runs at a time.
    private var queue: [QueuedOperation] = []
    private var draining = false
    /// The task running the current operation's body. `cancelInstall()` and `disable()` cancel it
    /// to interrupt a running install; the operation handles the cancellation itself.
    private var currentTask: Task<Void, Never>?
    /// Disables (and removes) queued or running. While it is above zero, `enable` and `resume` are
    /// refused synchronously, so a toggle click during a stop cannot turn the recognizer back on.
    private var pendingDisables = 0
    /// Names the install whose progress is being reported, so a cancelled install's late progress
    /// callback never writes over a newer install's phase.
    private var installToken = 0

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
        case .active, .installing, .starting: true
        case .off, .confirming, .failed, .stopping: false
        }
    }

    /// The owner flipped the switch on. Shows the notice first, once.
    public func requestEnable() async {
        guard pendingDisables == 0 else { return }
        switch phase {
        case .off, .failed:
            if preferences.noticeAcknowledged {
                await enqueueEnable()
            } else {
                phase = .confirming
            }
        default:
            return
        }
    }

    /// The owner accepted the notice.
    public func confirmEnable() async {
        guard phase == .confirming else { return }
        preferences.noticeAcknowledged = true
        await enqueueEnable()
    }

    /// The owner dismissed the notice. Only acts while the notice is showing, so it can never
    /// break a stop in flight.
    public func cancelEnable() {
        guard phase == .confirming else { return }
        phase = .off
    }

    /// Tries again after a failure.
    public func retry() async {
        guard pendingDisables == 0, case .failed = phase else { return }
        await enqueueEnable()
    }

    /// Stops a running install. The partial file stays, so the next enable resumes. The phase reads
    /// `.stopping` until the install has returned. Does nothing once the download is done and only
    /// the start remains, so a dead Cancel is never shown.
    public func cancelInstall() {
        guard case .installing = phase, let task = currentTask else { return }
        phase = .stopping
        task.cancel()
    }

    /// Turns it off. The service stops; the model stays. Queued as one operation, so it runs after
    /// any enable it follows. A running install is cancelled first (the enable, seeing that, keeps
    /// the partial file and leaves the phase to this stop), and `.stopping` shows until the stop
    /// returns. While this is queued or running, enabling is refused.
    public func disable() async {
        pendingDisables += 1
        defer { pendingDisables -= 1 }
        phase = .stopping
        currentTask?.cancel()
        await enqueue { await self.runDisable() }
    }

    /// Turns it off and deletes the model, only after the recognizer has stopped. The stop and the
    /// delete are one operation with no suspension between them, so the model is never removed
    /// while the recognizer could be running.
    public func removeModel() async {
        pendingDisables += 1
        defer { pendingDisables -= 1 }
        phase = .stopping
        currentTask?.cancel()
        await enqueue {
            await self.runDisable()
            self.installer.remove()
        }
    }

    /// At launch: start the service when it is on and the model is there. Never downloads. Queued
    /// like an enable, so it serializes with a user enable or disable arriving at the same moment.
    public func resume() async {
        guard pendingDisables == 0, phase == .off, preferences.isEnabled else { return }
        guard installer.isInstalled else {
            preferences.isEnabled = false
            return
        }
        await enqueue {
            // The phase may have moved (the notice showing, an enable) while this waited its turn.
            guard self.pendingDisables == 0, self.phase == .off else { return }
            await self.runStart()
        }
    }

    /// Moves the phase to a non-idle value before returning, so a second toggle click, confirm or
    /// retry in the same turn is refused by its phase guard instead of queuing a second enable.
    private func enqueueEnable() async {
        phase = installer.isInstalled ? .starting : .installing(.downloading(nil))
        await enqueue { await self.runEnable() }
    }

    /// Appends an operation and suspends until the consumer has run it to completion.
    private func enqueue(_ body: @escaping @MainActor () async -> Void) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            queue.append(QueuedOperation(body: body, done: continuation))
            startDraining()
        }
    }

    /// Starts the single consumer if it is not already running. Each operation runs inside its own
    /// task so `cancelInstall()` and `disable()` can cancel the one in flight.
    private func startDraining() {
        guard !draining else { return }
        draining = true
        Task { @MainActor in
            while !queue.isEmpty {
                let operation = queue.removeFirst()
                let task = Task { @MainActor in await operation.body() }
                currentTask = task
                await task.value
                currentTask = nil
                operation.done.resume()
            }
            draining = false
        }
    }

    private func runEnable() async {
        // A disable queued ahead of this enable (or arriving during it) owns the model now.
        guard pendingDisables == 0 else { return }
        if !installer.isInstalled {
            phase = .installing(.downloading(nil))
            installToken += 1
            let token = installToken
            do {
                try await installer.install { [weak self] progress in
                    Task { @MainActor in
                        guard let self, self.installToken == token, case .installing = self.phase
                        else { return }
                        self.phase = .installing(progress)
                    }
                }
            } catch {
                // Cancelled by cancelInstall() or by a disable. The partial file is kept. A plain
                // cancel settles to .off; a cancel by a disable leaves the phase to the stop.
                if error is CancellationError || Task.isCancelled {
                    if pendingDisables == 0 {
                        phase = .off
                    }
                    return
                }
                preferences.isEnabled = false
                phase = .failed(Self.message(for: error))
                return
            }
        }
        // A disable interrupted the install: do not start the recognizer.
        guard pendingDisables == 0 else { return }
        preferences.isEnabled = true
        await runStart()
    }

    /// Starts the recognizer, holding `.starting` until it is up. Skips a start that a disable
    /// arriving during it has taken over. Callers have already checked the phase allows a start.
    private func runStart() async {
        guard pendingDisables == 0 else { return }
        phase = .starting
        let started = await supervisor.startRecognizer()
        guard pendingDisables == 0 else { return }
        // The owner's choice stays on, so the next launch tries again; the phase tells the truth.
        phase = started ? .active : .failed("The speech service did not start. Try again.")
    }

    private func runDisable() async {
        preferences.isEnabled = false
        await supervisor.stopRecognizer()
        phase = .off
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
