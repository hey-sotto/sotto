// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// Tests for `LockController`, the observable view model behind the Lock/Panic surface.
///
/// The controller drives the orchestrator control plane through an injected `LockControl`
/// so these run with no network: a fake records the calls and chooses the outcome.
@MainActor
final class LockControllerTests: XCTestCase {
    func testLockNowLocksAndRecordsTheCall() async {
        let control = FakeLockControl()
        let controller = LockController(control: control)

        await controller.lock()

        XCTAssertEqual(control.lockCalls, 1)
        XCTAssertEqual(controller.state, .locked)
        XCTAssertNil(controller.lastError)
        XCTAssertFalse(controller.isBusy)
    }

    func testUnlockPassesTheKeyAndUnlocks() async {
        let control = FakeLockControl()
        let controller = LockController(control: control, initialState: .locked)

        await controller.unlock(key: "c2VjcmV0")

        XCTAssertEqual(control.unlockedKeys, ["c2VjcmV0"])
        XCTAssertEqual(controller.state, .unlocked)
        XCTAssertNil(controller.lastError)
    }

    func testUnlockWithoutAKeyIsAllowed() async {
        let control = FakeLockControl()
        let controller = LockController(control: control, initialState: .locked)

        await controller.unlock(key: nil)

        XCTAssertEqual(control.unlockedKeys, [nil])
        XCTAssertEqual(controller.state, .unlocked)
    }

    func testAFailedLockSurfacesAnErrorAndReflectsRealState() async {
        let control = FakeLockControl()
        control.lockError = LockControlError.http(status: 500, code: nil)
        control.readiness = .unlocked
        let controller = LockController(control: control)

        await controller.lock()

        XCTAssertNotNil(controller.lastError)
        // On failure the controller reconciles against the reported readiness rather than
        // optimistically claiming a state the orchestrator never reached.
        XCTAssertEqual(controller.state, .unlocked)
        XCTAssertFalse(controller.isBusy)
    }

    func testRefreshReadsTheReportedReadiness() async {
        let control = FakeLockControl()
        control.readiness = .locked
        let controller = LockController(control: control)

        await controller.refresh()

        XCTAssertEqual(controller.state, .locked)
    }

    func testIsBusyIsClearWhenIdle() async {
        let control = FakeLockControl()
        let controller = LockController(control: control)

        XCTAssertFalse(controller.isBusy)
        await controller.lock()
        XCTAssertFalse(controller.isBusy)
    }
}
