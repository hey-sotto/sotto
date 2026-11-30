// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import TransportClient

/// The listener-side pairing state machine, as the menu-bar UI sees it (transport.md
/// section 4.2). Each case names exactly what the pairing view should show.
public enum PairingState: Sendable, Equatable {
    /// Nothing started yet.
    case idle
    /// Opening the control socket and the pairing window.
    case connecting
    /// The ticket is ready; show its QR and wait for the phone to scan.
    case awaitingScan(ticket: String)
    /// Both ends derived the SAS; show the digits and the Confirm button.
    case awaitingConfirmation(ticket: String, sas: String, peerNodeId: String)
    /// This device is confirmed and the call is in flight: waiting for the other device's
    /// decision and the trust commit. Leaves on `paired` or `failed`. Not cancellable: the
    /// sidecar cannot retract a sent decision, so both sides still commit if the peer confirms.
    case confirming
    /// The peer is now trusted.
    case paired(nodeId: String)
    /// The human aborted the pairing.
    case cancelled
    /// Pairing failed; the message is safe to show.
    case failed(message: String)
}

/// A main-actor view model driving the listener pairing dance for the menu-bar UI.
///
/// It walks a `PairingDriver` through `offer`, `awaitSas`, then `confirm`, publishing a
/// `PairingState` the `PairingView` renders. The driver is injected so the flow is
/// tested against a fake; the app supplies one backed by a live `SidecarSession`.
///
/// The attempt runs in an owned task so a re-entrant `begin()` is ignored (a second
/// `pair.offer` would just draw `already_pairing`) and `cancel()` can both stop it and
/// keep it from later overwriting the `cancelled` state.
@MainActor
public final class PairingModel: ObservableObject {
    /// The current pairing state the view renders.
    @Published public private(set) var state: PairingState = .idle

    private let connect: @Sendable () async throws -> PairingDriver
    private var driver: PairingDriver?
    private(set) var pairingTask: Task<Void, Never>?

    /// Creates a model over a driver factory.
    ///
    /// - Parameter connect: Opens the control channel and returns a greeted driver.
    ///   Called once per pairing attempt.
    public init(connect: @escaping @Sendable () async throws -> PairingDriver) {
        self.connect = connect
    }

    /// Starts a pairing attempt: connect, offer, and wait for the SAS.
    ///
    /// Ignored while an attempt is already in flight; a finished attempt (paired,
    /// cancelled, or failed) can be restarted.
    ///
    /// - Parameter label: An optional human label recorded for the peer.
    public func begin(label: String? = nil) {
        guard canStart else {
            return
        }
        state = .connecting
        pairingTask = Task { [weak self] in
            await self?.runPairing(label: label)
        }
    }

    /// Confirms the SAS matched, committing trust (`match: true`, not `matched`).
    public func confirm() async {
        guard case .awaitingConfirmation = state, let driver else {
            return
        }
        state = .confirming
        // Nothing can change the state while this awaits: begin() is refused and cancel() is
        // inert while confirming, and reject() needs awaitingConfirmation. So no stale guard.
        do {
            let peer = try await driver.confirm(match: true)
            state = .paired(nodeId: peer.trustedNodeId)
        } catch {
            Self.log(error)
            state = .failed(message: Self.describe(error, afterConfirmSent: true))
        }
    }

    /// Shown when the other device did not confirm, said the numbers differ, or its window
    /// ended. The sidecar reports all three as `pairing_mismatch`, so one line covers them.
    public static let peerDidNotConfirmMessage =
        "The other device did not confirm in time, or said the numbers did not match. Start pairing again."
    /// Shown when this device's own pairing window ended before the confirm landed.
    public static let expiredMessage =
        "The pairing window ended. Start pairing again."
    /// Shown for any transport fault; the raw text is logged, never displayed.
    public static let lostContactMessage = "Lost contact with the pairing service. Try again."

    /// Shown when another pairing already holds the sidecar.
    public static let alreadyPairingMessage =
        "A pairing is already open. Wait for it to end, then try again."
    /// Shown when the other device could not be dialed (`dial_timeout`).
    public static let couldNotReachMessage =
        "Could not reach the other device. Check that it is on and nearby, then try again."
    /// Shown for a transport fault after the confirm was sent: the peer may have committed.
    public static let mayHaveFinishedMessage =
        "The pairing may or may not have finished. Check Devices before trying again."

    /// Plain wording for a failure; the sidecar's own text and connection reasons are logged,
    /// never shown. `afterConfirmSent` picks the softer line for a fault the peer could have
    /// outlived.
    private static func describe(_ error: Error, afterConfirmSent: Bool) -> String {
        if case let SidecarError.rpc(code, _) = error {
            switch code {
            case "pairing_mismatch":
                return peerDidNotConfirmMessage
            case "pairing_expired", "bad_params":
                return expiredMessage
            case "already_pairing":
                return alreadyPairingMessage
            case "dial_timeout":
                return couldNotReachMessage
            default:
                break
            }
        }
        return afterConfirmSent ? mayHaveFinishedMessage : lostContactMessage
    }

    private static func log(_ error: Error) {
        FileHandle.standardError.write(Data("pairing failed: \(error)\n".utf8))
    }

    /// Aborts an in-flight pairing: stops the attempt, tells the sidecar to cancel, and
    /// settles on `cancelled` without letting the stopped attempt revert the state.
    ///
    /// A no-op once the attempt has settled (paired, cancelled, failed, or never started),
    /// so wiring it to the window's `onDisappear` cannot clobber a completed `paired`
    /// state or fire a spurious `pair.cancel`. Also a no-op while `confirming`:
    /// `pair.cancel` after `pair.confirm` retracts nothing (the sidecar still
    /// answers `cancelled:true` and both sides commit if the peer confirms), so leaving
    /// mid-wait is not supported. The wait ends with the peer's own window.
    public func cancel() {
        guard !canStart, state != .confirming else {
            return
        }
        pairingTask?.cancel()
        let inFlight = driver
        driver = nil
        if let inFlight {
            Task { try? await inFlight.cancel() }
        }
        state = .cancelled
    }

    /// Rejects the pairing when the human sees the SAS does not match: tells the sidecar
    /// the codes differ so it aborts and adds nothing to either trust store (transport.md
    /// section 4.2). Only valid while awaiting confirmation.
    ///
    /// A "no" is irrevocable and safe, so the state settles on `cancelled` at once and a new
    /// `begin()` works. The `match: false` call can run until the peer's window ends; it is
    /// awaited here but writes no state afterwards, so a late result never lands in a newer
    /// attempt. The sidecar answers it with `pairing_mismatch`; that is the expected abort.
    public func reject() async {
        guard case .awaitingConfirmation = state, let driver else {
            return
        }
        self.driver = nil
        state = .cancelled
        _ = try? await driver.confirm(match: false)
    }

    private var canStart: Bool {
        switch state {
        case .idle, .paired, .cancelled, .failed:
            true
        case .connecting, .awaitingScan, .awaitingConfirmation, .confirming:
            false
        }
    }

    /// The attempt body, run inside `pairingTask`. Each step bails silently once the
    /// task is cancelled so a `cancel()` mid-flight never overwrites `cancelled`.
    private func runPairing(label: String?) async {
        do {
            let driver = try await connect()
            if Task.isCancelled {
                return
            }
            self.driver = driver
            let offer = try await driver.offer(label: label)
            if Task.isCancelled {
                return
            }
            state = .awaitingScan(ticket: offer.ticket)
            let sas = try await driver.awaitSas()
            if Task.isCancelled {
                return
            }
            state = .awaitingConfirmation(
                ticket: offer.ticket,
                sas: sas.digits,
                peerNodeId: sas.peerNodeId
            )
        } catch {
            if Task.isCancelled {
                return
            }
            Self.log(error)
            state = .failed(message: Self.describe(error, afterConfirmSent: false))
        }
    }
}
