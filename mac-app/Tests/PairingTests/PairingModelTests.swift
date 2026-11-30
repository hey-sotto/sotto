// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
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
        XCTAssertEqual(message, PairingModel.lostContactMessage)
    }

    func testAnAlreadyPairingErrorShowsAFixedLine() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "0", peerNodeId: "p"),
            confirmed: TrustedPeer(trustedNodeId: "p"),
            offerError: SidecarError.rpc(code: "already_pairing", message: "a pairing session is already active")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.alreadyPairingMessage))
    }

    func testADialTimeoutShowsAFixedReachLine() async {
        let driver = FakePairingDriver(
            offer: PairOffer(ticket: "t", windowS: 120, nonce: "n"),
            sas: PairingSas(digits: "0", peerNodeId: "p"),
            confirmed: TrustedPeer(trustedNodeId: "p"),
            offerError: SidecarError.rpc(code: "dial_timeout", message: "dial timed out")
        )
        let model = PairingModel { driver }

        model.begin()
        await model.pairingTask?.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.couldNotReachMessage))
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

    /// A silent peer's window end reaches the waiting side as `pairing_mismatch`, so the
    /// same line covers a timeout and a "no".
    func testPeerWindowEndArrivesAsMismatchAndReadsAsATimeoutToo() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.rpc(code: "pairing_mismatch", message: "window ended")))
        await confirming.value

        guard case let .failed(message) = model.state else {
            return XCTFail("expected failed, got \(model.state)")
        }
        XCTAssertTrue(message.contains("in time"))
    }

    func testOwnWindowEndedBadParamsReadsAsExpired() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.rpc(
            code: "bad_params",
            message: "no pairing is awaiting confirmation"
        )))
        await confirming.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.expiredMessage))
    }

    func testTransportErrorShowsAFixedPlainLineNotTheRawReason() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        await driver.finishConfirm(.failure(SidecarError.connectionFailed("socket closed")))
        await confirming.value

        XCTAssertEqual(model.state, .failed(message: PairingModel.mayHaveFinishedMessage))
    }

    /// `pair.cancel` after `pair.confirm` retracts nothing, so cancel (Esc, window close) is
    /// inert while waiting: no `pair.cancel` is sent and a late answer still lands.
    func testCancelWhileWaitingIsInertAndALateAnswerLandsAsPaired() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }

        model.cancel()
        XCTAssertEqual(model.state, .confirming)
        await driver.finishConfirm(.success(TrustedPeer(trustedNodeId: "a91c7f")))
        await confirming.value

        XCTAssertEqual(model.state, .paired(nodeId: "a91c7f"))
        for _ in 0 ..< 50 {
            await Task.yield()
        }
        let cancelled = await driver.wasCancelled
        XCTAssertFalse(cancelled)
    }

    func testRetryAfterAFailedWaitStartsAFreshAttempt() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let confirming = Task { await model.confirm() }
        await waitUntil(model, "confirming") { $0 == .confirming }
        await driver.finishConfirm(.failure(SidecarError.rpc(code: "pairing_mismatch", message: "x")))
        await confirming.value

        model.begin()
        await model.pairingTask?.value

        let offers = await driver.offerCount
        XCTAssertEqual(offers, 2)
        guard case .awaitingConfirmation = model.state else {
            return XCTFail("expected a fresh awaitingConfirmation, got \(model.state)")
        }
    }

    func awaitingConfirmation(_ driver: GatedConfirmDriver) async -> PairingModel {
        let model = PairingModel { driver }
        model.begin()
        await model.pairingTask?.value
        return model
    }

    func waitUntil(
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
