// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

/// The interleavings between `enable()`, `disable()`, `removeModel()` and `resume()`. The
/// invariant: every mutation is one operation on a serial queue that runs to completion before the
/// next starts, so none ever interleave. A start shows a non-idle phase, enabling is refused while
/// a disable is queued or running, and the recognizer is started only by an enable and always
/// stopped by a later disable.
@MainActor
final class MacTranscriptionModelConcurrencyTests: MacTranscriptionTestCase {
    /// (a) disable() cancels a running install. The install, seeing the cancellation, keeps the
    /// partial file and leaves the phase to the stop. The phase holds .stopping throughout, an
    /// enable requested anywhere in the window is refused, and the recognizer is never started.
    func testDisableDuringARunningInstallHoldsStoppingAndRefusesEnableThroughout() async {
        let (model, preferences, installer, supervising) = make(acknowledged: true, gated: true)
        let enabling = Task { await model.requestEnable() }
        await installer.awaitStarted()
        supervising.gateStop = true
        let disabling = Task { await model.disable() }
        await waitForPhase(model, .stopping)

        await model.requestEnable()
        XCTAssertEqual(model.phase, .stopping, "an enable during the cancel is refused")
        XCTAssertEqual(installer.installCalls, 1, "no second install starts")

        installer.release() // the cancelled install unwinds; the stop then runs
        await supervising.awaitStopEntered()
        XCTAssertEqual(model.phase, .stopping, "still stopping until the recognizer stop returns")
        await model.requestEnable()
        XCTAssertEqual(model.phase, .stopping, "an enable during the stop is refused")
        XCTAssertEqual(installer.installCalls, 1)

        supervising.releaseStop()
        await enabling.value
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertFalse(supervising.events.contains("start"), "the recognizer never started")
        XCTAssertEqual(supervising.events, ["stop"])
    }

    /// (b) disable() follows an enable() that is awaiting startRecognizer() on an installed model.
    /// The enable runs to completion first, then the stop, so the stop always follows the start.
    /// Final state is off, the switch is off, and the recognizer ends stopped.
    func testDisableWhileEnableAwaitsTheStartStopsAfterTheStart() async {
        let (model, preferences, _, supervising) = make(acknowledged: true, installed: true)
        supervising.gateStart = true
        let enabling = Task { await model.requestEnable() }
        await supervising.awaitStartEntered()
        let disabling = Task { await model.disable() }
        await waitForPhase(model, .stopping)
        XCTAssertEqual(model.phase, .stopping)

        supervising.releaseStart() // the start returns; enable bails, disable stops
        await enabling.value
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start", "stop"], "the recognizer stopped after it started")
    }

    /// (c) enable, disable, enable in quick succession ends active and consistent.
    func testEnableDisableEnableEndsActiveAndConsistent() async {
        let (model, preferences, _, supervising) = make(acknowledged: true, installed: true)
        await model.requestEnable()
        XCTAssertEqual(model.phase, .active)
        await model.disable()
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        await model.requestEnable()
        XCTAssertEqual(model.phase, .active)
        XCTAssertTrue(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start", "stop", "start"])
    }

    /// (d) removeModel() during a running install deletes only after the stop, never while the
    /// recognizer could be running, and never starts a second download.
    func testRemovingDuringARunningInstallDeletesOnlyAfterTheStop() async {
        let (model, _, installer, supervising) = make(acknowledged: true, gated: true)
        let enabling = Task { await model.requestEnable() }
        await installer.awaitStarted()
        supervising.gateStop = true
        let removing = Task { await model.removeModel() }
        await waitForPhase(model, .stopping)

        installer.release()
        await supervising.awaitStopEntered()
        await model.requestEnable()
        XCTAssertEqual(model.phase, .stopping, "an enable during the stop is refused")
        XCTAssertEqual(installer.installCalls, 1, "no second download")
        XCTAssertEqual(installer.removeCalls, 0, "not deleted until the stop returns")

        supervising.releaseStop()
        await enabling.value
        await removing.value
        XCTAssertEqual(installer.removeCalls, 1)
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(supervising.events.contains("start"), "the recognizer never started")
    }

    /// (e) A second enable while the first start is in flight is refused, so the recognizer is
    /// started only once and the first start's handle is never lost. The switch reads on (a
    /// non-idle phase) throughout the start, not off.
    func testEnableAgainDuringAPendingStartStartsTheRecognizerOnlyOnce() async {
        let (model, preferences, _, supervising) = make(acknowledged: true, installed: true)
        supervising.gateStart = true
        let first = Task { await model.requestEnable() }
        await supervising.awaitStartEntered()
        XCTAssertTrue(model.isOn, "the switch reads on while the recognizer is starting")

        let second = Task { await model.requestEnable() }
        supervising.releaseStart()
        await first.value
        await second.value
        XCTAssertEqual(model.phase, .active)
        XCTAssertTrue(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start"], "the recognizer started exactly once")
    }

    /// (f) A launch-time resume() racing a user enable() serializes: whichever runs first starts
    /// the recognizer, the other is skipped, so there is exactly one start and the end is active.
    func testResumeAtLaunchRacingAUserEnableStartsOnce() async {
        let (model, preferences, _, supervising) = make(enabled: true, acknowledged: true, installed: true)
        supervising.gateStart = true
        let resuming = Task { await model.resume() }
        let enabling = Task { await model.requestEnable() }
        await supervising.awaitStartEntered()

        supervising.releaseStart()
        await resuming.value
        await enabling.value
        XCTAssertEqual(model.phase, .active)
        XCTAssertTrue(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start"], "only one start despite the race")
    }

    /// (g) Two disables issued at the same moment serialize: both stops run, an enable attempted
    /// while they are pending is refused, and the model ends off with the recognizer stopped. No
    /// enable can slip into a gap and revive the recognizer.
    func testTwoConcurrentDisablesSerializeAndRefuseEnable() async {
        let (model, preferences, installer, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        XCTAssertEqual(supervising.events, ["start"])
        supervising.gateStop = true
        let first = Task { await model.disable() }
        await supervising.awaitStopEntered()
        let second = Task { await model.disable() }

        await model.requestEnable()
        XCTAssertFalse(model.isOn, "no revival while disables are pending")
        XCTAssertEqual(installer.installCalls, 0)

        supervising.releaseStop()
        await first.value
        await second.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events.filter { $0 == "start" }.count, 1, "the recognizer was not revived")
        XCTAssertEqual(supervising.events.filter { $0 == "stop" }.count, 2, "both disables stopped")
    }

    /// (h) cancelEnable() during a stop is a no-op: it never breaks the .stopping hold, so a stray
    /// call cannot flip the switch mid-stop.
    func testCancelEnableDuringAStopIsANoOp() async {
        let (model, preferences, _, supervising) = make(enabled: true, acknowledged: true, installed: true)
        await model.resume()
        supervising.gateStop = true
        let disabling = Task { await model.disable() }
        await supervising.awaitStopEntered()
        XCTAssertEqual(model.phase, .stopping)

        model.cancelEnable()
        XCTAssertEqual(model.phase, .stopping, "cancelEnable during a stop changes nothing")

        supervising.releaseStop()
        await disabling.value
        XCTAssertEqual(model.phase, .off)
        XCTAssertFalse(preferences.isEnabled)
        XCTAssertEqual(supervising.events, ["start", "stop"])
    }

    /// (i) cancelInstall() during the start is a no-op: the download is already done, so there is
    /// no running install to cancel and the start completes.
    func testCancelInstallDuringTheStartDoesNothing() async {
        let (model, _, _, supervising) = make(acknowledged: true, installed: true)
        supervising.gateStart = true
        let enabling = Task { await model.requestEnable() }
        await supervising.awaitStartEntered()

        model.cancelInstall()
        supervising.releaseStart()
        await enabling.value
        XCTAssertEqual(model.phase, .active, "a cancel during the start does nothing")
        XCTAssertEqual(supervising.events, ["start"])
    }

    /// (j) removeModel() during a start stops the recognizer after it is up and deletes only then.
    func testRemovingDuringAStartStopsThenDeletes() async {
        let (model, _, installer, supervising) = make(enabled: true, acknowledged: true, installed: true)
        supervising.gateStart = true
        let starting = Task { await model.resume() }
        await supervising.awaitStartEntered()
        let removing = Task { await model.removeModel() }
        await waitForPhase(model, .stopping)
        XCTAssertEqual(installer.removeCalls, 0, "not removed while the start is in flight")

        supervising.releaseStart()
        await starting.value
        await removing.value
        XCTAssertEqual(installer.removeCalls, 1)
        XCTAssertEqual(model.phase, .off)
        XCTAssertEqual(supervising.events, ["start", "stop"], "stopped after the start, then removed")
    }

    /// (g) A resume() queued before the notice shows must not overwrite it: the body re-checks the
    /// phase when it runs. The tasks run in order on the main actor, so the notice shows after the
    /// resume is queued and before the consumer starts it.
    func testResumeQueuedBeforeTheNoticeShowsLeavesTheNoticeAlone() async {
        let (model, _, _, supervising) = make(enabled: true, installed: true)
        let resuming = Task { await model.resume() }
        let requesting = Task { await model.requestEnable() }
        await resuming.value
        await requesting.value
        XCTAssertEqual(model.phase, .confirming, "the notice stays showing")
        XCTAssertEqual(supervising.events, [], "the queued resume did not start the recognizer")
    }

    /// (h) Two retries in the same turn after a failed install make one install attempt: the
    /// second is refused at once because the first already moved the phase off .failed.
    func testTwoRetriesInTheSameTurnAfterAFailedInstallInstallOnce() async {
        let (model, _, installer, _) = make(acknowledged: true, failure: .offline)
        await model.requestEnable()
        XCTAssertEqual(installer.installCalls, 1)
        guard case .failed = model.phase else { return XCTFail("expected a failed phase") }

        let first = Task { await model.retry() }
        let second = Task { await model.retry() }
        await first.value
        await second.value
        XCTAssertEqual(installer.installCalls, 2, "one retry, not two")
    }

    /// (i) Two confirms in the same turn enqueue one enable.
    func testTwoConfirmsInTheSameTurnInstallOnce() async {
        let (model, _, installer, _) = make(failure: .offline)
        await model.requestEnable()
        XCTAssertEqual(model.phase, .confirming)

        let first = Task { await model.confirmEnable() }
        let second = Task { await model.confirmEnable() }
        await first.value
        await second.value
        XCTAssertEqual(installer.installCalls, 1)
    }
}
