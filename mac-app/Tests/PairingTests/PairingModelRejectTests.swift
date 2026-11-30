// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
@testable import Pairing
import TransportClient
import XCTest

/// A "no" settles at once and never traps the user (split out to keep the main suite small).
@MainActor
extension PairingModelTests {
    /// Saying "no" must never show "Confirmed on this device", and settles at once: the reject
    /// call is not awaited for the state.
    func testRejectNeverPassesThroughTheWaitingStageAndSettlesAtOnce() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        var seen: [PairingState] = []
        let sub = model.$state.sink { seen.append($0) }
        let rejecting = Task { await model.reject() }
        await waitUntil(model, "cancelled") { $0 == .cancelled }

        // The reject call is still parked, yet the state is already settled.
        XCTAssertEqual(model.state, .cancelled)
        await driver.finishConfirm(.failure(SidecarError.rpc(code: "pairing_mismatch", message: "x")))
        await rejecting.value
        sub.cancel()

        XCTAssertEqual(model.state, .cancelled)
        XCTAssertFalse(seen.contains(.confirming))
    }

    /// After a "no" the user can start again while the old reject call is still parked, and the
    /// old call's late result never lands in the new attempt.
    func testBeginWorksWhileTheRejectCallIsParkedAndALateResultDoesNotLand() async {
        let driver = GatedConfirmDriver()
        let model = await awaitingConfirmation(driver)
        let rejecting = Task { await model.reject() }
        await waitUntil(model, "cancelled") { $0 == .cancelled }

        model.begin()
        await model.pairingTask?.value
        guard case .awaitingConfirmation = model.state else {
            return XCTFail("begin() did not start a new attempt, state is \(model.state)")
        }
        let offers = await driver.offerCount
        XCTAssertEqual(offers, 2)

        await driver.finishConfirm(.failure(SidecarError.rpc(code: "pairing_mismatch", message: "late")))
        await rejecting.value

        guard case .awaitingConfirmation = model.state else {
            return XCTFail("a late reject result changed the new attempt: \(model.state)")
        }
    }
}
