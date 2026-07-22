// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The packaged connectivity smoke gate (transport spec section 9).
//!
//! Where the other integration tests drive in-process [`Sidecar`] instances, this
//! one drives the **packaged binary**: it runs `sotto-sidecar smoke`'s harness
//! against the very executable `cargo` just built, spawning real listener, dialer,
//! and intruder processes that talk over their own control sockets. That is the
//! executable form of the Phase 0 exit criterion, so it covers the CLI surface,
//! on-disk key persistence across a real process restart, and the loopback test
//! service, none of which an in-process test exercises.
//!
//! Steps 1 to 5 and 8 are deterministic on a single host and required green
//! (transport spec 9.2). Step 6 needs a relay and is skipped when none is
//! configured; step 7 (direct upgrade) is best-effort here because a CI sandbox
//! may not hole-punch.
//!
//! [`Sidecar`]: sotto_sidecar::node::Sidecar

use std::time::Duration;

use sotto_sidecar::smoke::{self, SmokeOptions, StepStatus, REQUIRED_STEPS};

/// Run the harness once against the binary under test with the default (offline,
/// relay-disabled) options.
async fn run_gate() -> smoke::SmokeReport {
    let options = SmokeOptions {
        binary: env!("CARGO_BIN_EXE_sotto-sidecar").into(),
        ..SmokeOptions::default()
    };
    smoke::run(options).await.expect("the smoke harness ran")
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn packaged_smoke_gate_is_green() {
    let report = run_gate().await;

    // Every step in section 9.1 is reported, in order, exactly once.
    let numbers: Vec<u8> = report.steps.iter().map(|s| s.number).collect();
    assert_eq!(numbers, vec![1, 2, 3, 4, 5, 6, 7, 8], "{}", report.render());

    // The required set is green (transport spec 9.2).
    for number in REQUIRED_STEPS {
        let step = report.step(*number).expect("step is reported");
        assert_eq!(
            step.status,
            StepStatus::Pass,
            "required step {number} ({}) is not green: {}\n{}",
            step.name,
            step.detail,
            report.render()
        );
        assert!(step.required, "step {number} must be marked required");
    }

    // Relay fallback needs a relay URL; unconfigured it is skipped, never failed.
    let relay = report.step(6).expect("step 6 is reported");
    assert_eq!(relay.status, StepStatus::Skip, "{}", relay.detail);
    assert!(!relay.required);

    // Direct upgrade is xfail-allowed in a CI sandbox that cannot hole-punch.
    let direct = report.step(7).expect("step 7 is reported");
    assert!(
        matches!(direct.status, StepStatus::Pass | StepStatus::Xfail),
        "step 7 must not hard-fail when it is not required: {}",
        direct.detail
    );
    assert!(!direct.required);

    assert!(report.ok(), "the gate must pass:\n{}", report.render());

    // The JSON form the CI script consumes carries the same verdict.
    let parsed: serde_json::Value = serde_json::from_str(&report.to_json()).expect("valid JSON");
    assert_eq!(parsed["ok"], true);
    assert_eq!(parsed["steps"].as_array().expect("steps array").len(), 8);
}

/// A step timeout short enough to trip is reported as a failure, not a hang: the
/// gate always terminates with a verdict.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn an_exceeded_step_deadline_fails_rather_than_hangs() {
    let options = SmokeOptions {
        binary: env!("CARGO_BIN_EXE_sotto-sidecar").into(),
        step_timeout: Duration::from_millis(1),
        ..SmokeOptions::default()
    };
    let report = smoke::run(options)
        .await
        .expect("the harness returns a report");
    assert!(!report.ok(), "an impossible deadline must not report green");
    assert_eq!(report.step(1).expect("step 1").status, StepStatus::Fail);
    // Once a step fails the rest are reported as not run, so the gate stops
    // rather than cascading eight deadline waits.
    let step_two = report.step(2).expect("step 2");
    assert_eq!(step_two.status, StepStatus::Fail);
    assert!(step_two.detail.contains("not run"), "{}", step_two.detail);
}
