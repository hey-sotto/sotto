// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import Supervisor
import XCTest

/// Tests for the pure HTTP-status to `LockState` mapping the readiness probe uses.
///
/// The orchestrator's `/health/ready` reports the panic lock (issue #312): a 200 means
/// the store is serving, a 503 whose error code is `orchestrator_locked` means locked,
/// and any other reachable response (a backend-down 503) means unlocked-but-degraded.
/// A transport failure is indistinguishable from a stopped orchestrator, so it maps to
/// `unknown` rather than guessing.
final class LockControlTests: XCTestCase {
    func testReadyStatusMapsToUnlocked() {
        let body = Data(#"{"status": "ready"}"#.utf8)
        XCTAssertEqual(HTTPLockControl.lockState(status: 200, body: body), .unlocked)
    }

    func testLockedErrorCodeMapsToLocked() {
        let body = Data(#"{"error": {"code": "orchestrator_locked"}}"#.utf8)
        XCTAssertEqual(HTTPLockControl.lockState(status: 503, body: body), .locked)
    }

    func testBackendDownMapsToUnlocked() {
        // A 503 that is not the lock code means the orchestrator is up and unlocked but
        // its model backend is unreachable, which is not a locked store.
        let body = Data(#"{"error": {"code": "model_backend_unavailable"}}"#.utf8)
        XCTAssertEqual(HTTPLockControl.lockState(status: 503, body: body), .unlocked)
    }

    func testUnparseableBodyMapsToUnknown() {
        let body = Data("not json".utf8)
        XCTAssertEqual(HTTPLockControl.lockState(status: 503, body: body), .unknown)
    }

    func testDefaultBaseURLIsTheNativeOrchestrator() {
        let control = HTTPLockControl()
        XCTAssertEqual(control.baseURL.absoluteString, "http://127.0.0.1:8000")
    }
}
