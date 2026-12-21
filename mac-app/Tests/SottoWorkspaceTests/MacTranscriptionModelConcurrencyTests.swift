// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import Supervisor
import XCTest

/// The interleavings between `enable()`, `disable()` and `removeModel()`. The invariant: one
/// `operation` generation guards every write after an `await`, and a `disable()` owns the model
/// exclusively (`.stopping` throughout), awaiting the install and the start before it stops, so a
/// stale enable continuation never revives the recognizer and the stop always follows the start.
@MainActor
final class MacTranscriptionModelConcurrencyTests: MacTranscriptionTestCase {
    /// (a) disable() cancels a running install. When the cancelled install unwinds, the enable()
    /// continuation resumes first (it registered its await before disable did), so the guard is
    /// what keeps it from writing state. The phase must never flip to .off or .active until
    /// disable() finishes, an enable requested anywhere in the window is refused, and the
    /// recognizer is never started.
    func testDisableDuringARunningInstallHoldsStoppingAndRefusesEnableThroughout() async {
        let (model, preferences, installer, supervising) = make(acknowledged: true, gated: true)
        let enabling = Task { await model.requestEnable() }
        await waitUntil { installer.started }
        supervising.gateStop = true
        let disabling = Task { await model.disable() }
        await waitUntil { model.phase == .stopping }

        await model.requestEnable()
        XCTAssertEqual(model.phase, .stopping, "an enable during the cancel is refused")
        XCTAssertEqual(installer.installCalls, 1, "no second install starts")

        installer.release() // the cancelled install unwinds; enable()'s continuation runs first
        await waitUntil { supervising.stopStarted }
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

    /// (b) disable() interrupts an enable() that is awaiting startRecognizer() on an installed
    /// model. disable() awaits that start task, so the stop always follows the start. Final state
    /// is off, the switch is off, and the recognizer ends stopped.
    func testDisableWhileEnableAwaitsTheStartStopsAfterTheStart() async {
        let (model, preferences, _, supervising) = make(acknowledged: true, installed: true)
        supervising.gateStart = true
        let enabling = Task { await model.requestEnable() }
        await waitUntil { supervising.startStarted }
        let disabling = Task { await model.disable() }
        await waitUntil { model.phase == .stopping }
        XCTAssertEqual(model.phase, .stopping)

        supervising.releaseStart() // the start returns; enable() bails, disable() stops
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
        await waitUntil { installer.started }
        supervising.gateStop = true
        let removing = Task { await model.removeModel() }
        await waitUntil { model.phase == .stopping }

        installer.release()
        await waitUntil { supervising.stopStarted }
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
}
