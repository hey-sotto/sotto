// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation

/// The main-actor view model behind the Lock/Panic control surface (issue #313).
///
/// It drives the orchestrator's re-entrant panic lock (issue #312) through an injected
/// `LockControl`, and publishes a lock state the menu bar and workspace render against:
/// a "Lock now" action, a global hotkey, and a re-unlock affordance all funnel through
/// here. The lock is the floor against physical seizure of the Mac (epic #309): it drops
/// the in-RAM key so the store can no longer be read.
///
/// State is reconciled against what the orchestrator actually reports: a successful lock
/// or unlock sets the state directly, but a failure re-reads readiness rather than
/// optimistically claiming a state the store never reached.
@MainActor
public final class LockController: ObservableObject {
    /// The last known lock state, for the UI to render.
    @Published public private(set) var state: LockState
    /// A human-readable description of the most recent failure, or `nil` when the last
    /// action succeeded.
    @Published public private(set) var lastError: String?
    /// Whether a lock/unlock/refresh is in flight, so the UI can disable its controls.
    @Published public private(set) var isBusy: Bool = false

    private let control: LockControl

    /// Creates a lock controller.
    ///
    /// - Parameters:
    ///   - control: The orchestrator control plane. Defaults to the native HTTP client.
    ///   - initialState: The state to start in before the first refresh. Defaults to
    ///     `unknown`.
    public init(control: LockControl = HTTPLockControl(), initialState: LockState = .unknown) {
        self.control = control
        state = initialState
    }

    /// Panic-lock the orchestrator: drop the in-RAM key and stop serving turns.
    ///
    /// Idempotent on the orchestrator, so triggering it while already locked is harmless.
    public func lock() async {
        await run {
            try await control.lock()
            state = .locked
        }
    }

    /// Lift the panic lock, holding the session key again when encryption is on.
    ///
    /// - Parameter key: The base64 session key from the paired phone, or `nil` when
    ///   field-level encryption is off.
    public func unlock(key: String?) async {
        await run {
            try await control.unlock(key: key)
            state = .unlocked
        }
    }

    /// Re-read the store's lock state from the orchestrator's readiness probe.
    public func refresh() async {
        isBusy = true
        defer { isBusy = false }
        state = await control.readiness()
    }

    /// Runs an action, marking busy for its duration and reconciling state on failure.
    ///
    /// On success the action has already set the intended state. On failure the reported
    /// readiness is read back so the UI reflects the store's real state, and the error is
    /// surfaced for display.
    ///
    /// - Parameter action: The control-plane action to run.
    private func run(_ action: () async throws -> Void) async {
        isBusy = true
        defer { isBusy = false }
        do {
            try await action()
            lastError = nil
        } catch {
            lastError = Self.describe(error)
            state = await control.readiness()
        }
    }

    /// A short, user-facing description of a control-plane failure.
    ///
    /// - Parameter error: The thrown error.
    /// - Returns: A one-line message for the panel.
    private static func describe(_ error: Error) -> String {
        switch error {
        case LockControlError.transport:
            "The orchestrator is not reachable."
        case let LockControlError.http(status, code):
            if code == "key_mismatch" {
                "The key does not match this Mac's data. Restore the key from the phone's backup."
            } else if code == "key_required" {
                "This Mac holds no usable key. Unlock from the paired phone."
            } else if let code {
                "The orchestrator refused the request (\(code))."
            } else {
                "The orchestrator refused the request (HTTP \(status))."
            }
        default:
            error.localizedDescription
        }
    }
}
