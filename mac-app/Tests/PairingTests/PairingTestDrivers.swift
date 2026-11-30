// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Pairing
import TransportClient

/// A scripted pairing driver that records what the model asked of it.
actor FakePairingDriver: PairingDriver {
    private let offerResult: PairOffer
    private let sasResult: PairingSas
    private let confirmResult: TrustedPeer
    private let offerError: Error?

    private(set) var offeredLabel: String?
    private(set) var confirmedMatch: Bool?
    private(set) var wasCancelled = false
    private(set) var offerCount = 0

    init(
        offer: PairOffer,
        sas: PairingSas,
        confirmed: TrustedPeer,
        offerError: Error? = nil
    ) {
        offerResult = offer
        sasResult = sas
        confirmResult = confirmed
        self.offerError = offerError
    }

    func offer(label: String?) async throws -> PairOffer {
        offerCount += 1
        offeredLabel = label
        if let offerError {
            throw offerError
        }
        return offerResult
    }

    func awaitSas() async throws -> PairingSas {
        sasResult
    }

    func confirm(match: Bool) async throws -> TrustedPeer {
        confirmedMatch = match
        if !match {
            // Mirror the sidecar: a match:false confirm aborts with pairing_mismatch and
            // returns no trusted peer (transport.md section 4.2).
            throw SidecarError.rpc(code: "pairing_mismatch", message: "the codes did not match")
        }
        return confirmResult
    }

    func cancel() async throws {
        wasCancelled = true
    }
}

/// A driver that parks in `awaitSas` until `cancel()` unblocks it, so the cancel path
/// (and its no-revert guarantee) can be tested deterministically.
actor ParkingPairingDriver: PairingDriver {
    private let offerResult: PairOffer
    private var sasContinuation: CheckedContinuation<PairingSas, Error>?
    private(set) var wasCancelled = false

    init(offer: PairOffer) {
        offerResult = offer
    }

    func offer(label _: String?) async throws -> PairOffer {
        offerResult
    }

    func awaitSas() async throws -> PairingSas {
        try await withCheckedThrowingContinuation { continuation in
            sasContinuation = continuation
        }
    }

    func confirm(match _: Bool) async throws -> TrustedPeer {
        TrustedPeer(trustedNodeId: "unused")
    }

    func cancel() async throws {
        wasCancelled = true
        sasContinuation?.resume(throwing: SidecarError.closed)
        sasContinuation = nil
    }
}

/// A driver whose `confirm(match: true)` parks until the test settles it, so the waiting
/// phase is observable. Each `offer` hands back a fresh SAS so a retry can be counted.
actor GatedConfirmDriver: PairingDriver {
    private var confirmContinuation: CheckedContinuation<TrustedPeer, Error>?
    private var pendingResult: Result<TrustedPeer, Error>?
    private(set) var wasCancelled = false
    private(set) var offerCount = 0

    func offer(label _: String?) async throws -> PairOffer {
        offerCount += 1
        return PairOffer(ticket: "t", windowS: 120, nonce: "n")
    }

    func awaitSas() async throws -> PairingSas {
        PairingSas(digits: "418 209", peerNodeId: "a91c7f")
    }

    func confirm(match _: Bool) async throws -> TrustedPeer {
        if let pendingResult {
            self.pendingResult = nil
            return try pendingResult.get()
        }
        return try await withCheckedThrowingContinuation { confirmContinuation = $0 }
    }

    /// Settles the parked confirm, or the next one if none has parked yet.
    func finishConfirm(_ result: Result<TrustedPeer, Error>) {
        if let confirmContinuation {
            self.confirmContinuation = nil
            confirmContinuation.resume(with: result)
        } else {
            pendingResult = result
        }
    }

    func cancel() async throws {
        wasCancelled = true
    }
}
