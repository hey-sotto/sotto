// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Pairing
import TransportClient
import XCTest

@MainActor
final class PairingModelTests: XCTestCase {
    func testBeginWalksThroughToAwaitingConfirmation() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "nodeac4h2z2", windowS: 120, nonce: "b3f19a"),
            sas: PairingSas(digits: "418 209", peerNodeId: "a91c7f"),
            confirmed: TrustedPeer(trustedNodeId: "a91c7f")
        )
        let model = PairingModel { driver }

        model.begin(label: "Pixel 8 (work)")
        await model.pairingTask?.value

        XCTAssertEqual(
            model.state,
            .awaitingConfirmation(ticket: "nodeac4h2z2", sas: "418 209", peerNodeId: "a91c7f")
        )
        let label = await driver.offeredLabel
        XCTAssertEqual(label, "Pixel 8 (work)")
    }

    func testConfirmReachesPairedAndSendsMatchTrue() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "418 209", peerNodeId: "a91c7f"),
            confirmed: TrustedPeer(trustedNodeId: "a91c7f")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value
        await model.confirm()

        XCTAssertEqual(model.state, .paired(nodeId: "a91c7f"))
        let match = await driver.confirmedMatch
        XCTAssertEqual(match, true)
    }

    func testRejectSendsMatchFalseAndReachesCancelled() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "418 209", peerNodeId: "a91c7f"),
            confirmed: TrustedPeer(trustedNodeId: "a91c7f")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value
        await model.reject()

        // The sidecar's pairing_mismatch abort is expected, not a failure; nothing trusted.
        XCTAssertEqual(model.state, .cancelled)
        let match = await driver.confirmedMatch
        XCTAssertEqual(match, false)
    }

    func testCancelAfterPairedDoesNotRevertTheState() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "418 209", peerNodeId: "a91c7f"),
            confirmed: TrustedPeer(trustedNodeId: "a91c7f")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value
        await model.confirm()
        XCTAssertEqual(model.state, .paired(nodeId: "a91c7f"))

        // Closing the window after a successful pair (onDisappear -> cancel) is a no-op.
        model.cancel()
        XCTAssertEqual(model.state, .paired(nodeId: "a91c7f"))
    }

    func testConnectFailureBecomesFailedState() async {
        let model = PairingModel {
            throw SidecarError.connectionFailed("no socket at path")
        }

        model.begin()
        await model.pairingTask?.value

        guard case let .failed(message) = model.state else {
            return XCTFail("expected a failed state, got \(model.state)")
        }
        XCTAssertEqual(message, "no socket at path")
    }

    func testRpcErrorSurfacesTheSidecarMessage() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "0", peerNodeId: "p"),
            confirmed: TrustedPeer(trustedNodeId: "p"),
            offerError: SidecarError.rpc(code: "already_pairing", message: "a pairing session is already active")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value

        XCTAssertEqual(model.state, .failed(message: "a pairing session is already active"))
    }

    func testASecondBeginWhileInFlightIsIgnored() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "418 209", peerNodeId: "a91c7f"),
            confirmed: TrustedPeer(trustedNodeId: "a91c7f")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value
        // The first attempt has settled on awaitingConfirmation (not a terminal state);
        // a second begin must be ignored so it does not issue a duplicate pair.offer.
        model.begin()
        await model.pairingTask?.value

        let offers = await driver.offerCount
        XCTAssertEqual(offers, 1)
    }

    func testCancelStopsTheAttemptAndDoesNotRevertState() async {
        let driver = ParkingPairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n")
        )
        let model = PairingModel { driver }

        model.begin()
        await waitUntilAwaitingScan(model)

        model.cancel()
        await model.pairingTask?.value

        XCTAssertEqual(model.state, .cancelled)
        let cancelled = await driver.wasCancelled
        XCTAssertTrue(cancelled)
    }

    // MARK: Waiting for the other device (confirm in flight)

    func testWaitingStateShowsWhileConfirmIsInFlightThenPaired() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)

        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }
        // No result has landed, so the screen is in the explicit waiting phase.
        XCTAssertEqual(model.state, .confirming)

        await driver.finishConfirm(.success(TrustedPeer(trustedNodeId: "a91c7f")))
        await confirming.value
        XCTAssertEqual(model.state, .paired(nodeId: "a91c7f"))
    }

    func testPeerRejectingLeavesWaitingWithAPlainMessage() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.rpc(
            code: "pairing_mismatch",
            message: "the short-auth-string did not match on both sides"
        )))
        await confirming.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.peerDidNotConfirmMessage))
    }

    func testExpiryLeavesWaitingWithAPlainMessage() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.rpc(
            code: "pairing_expired",
            message: "the other device did not confirm in time"
        )))
        await confirming.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.expiredMessage))
    }

    func testTransportErrorLeavesWaitingWithTheReason() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.connectionFailed("socket closed")))
        await confirming.value

        XCTAssertEqual(model.state, .failed(message: "socket closed"))
    }

    func testCancelWhileWaitingAbortsAndALateResultDoesNotRevertIt() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        model.cancel()
        XCTAssertEqual(model.state, .cancelled)
        await driver.finishConfirm(.success(TrustedPeer(trustedNodeId: "a91c7f")))
        await confirming.value

        XCTAssertEqual(model.state, .cancelled)
        for _ in 0 ..< 50 {
            await Task.yield()
        }
        let cancelled = await driver.wasCancelled
        XCTAssertTrue(cancelled)
    }

    func testRetryAfterAFailedWaitStartsAFreshAttempt() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }
        await driver.finishConfirm(.failure(SidecarError.rpc(code: "pairing_expired", message: "x")))
        await confirming.value

        model.begin()
        await model.pairingTask?.value

        let offers = await driver.offerCount
        XCTAssertEqual(offers, 2)
        guard case .awaitingConfirmation = model.state else {
            return XCTFail("expected a fresh awaitingConfirmation, got \(model.state)")
        }
    }

    private func awaitingConfirmation(_ driver: GatedConfirmDriver) async -> PairingModel {
        let model = PairingModel { driver }
        model.begin()
        await model.pairingTask?.value
        return model
    }

    private func waitUntil(
        _ model: PairingModel,
        _ what: String,
        _ predicate: (PairingState) -> Bool
    ) async {
        for _ in 0 ..< 2000 {
            if predicate(model.state) {
                return
            }
            await Task.yield()
        }
        XCTFail("never reached \(what); state is \(model.state)")
    }

    private func waitUntilAwaitingScan(_ model: PairingModel) async {
        for _ in 0 ..< 1000 {
            if case .awaitingScan = model.state {
                return
            }
            await Task.yield()
        }
        XCTFail("never reached awaitingScan; state is \(model.state)")
    }
}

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
