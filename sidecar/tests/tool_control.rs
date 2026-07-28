// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! App-control message plane integration tests (tools.md section 3).
//!
//! Two sidecar instances stand in for the Mac (listener) and the phone (dialer):
//! the dialer opens the control stream over iroh and the listener surfaces it,
//! allowlist-gated, so the whole relay is exercised with no phone. The "fake peer"
//! is just the second in-process sidecar driven directly.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use serde_json::json;
use sotto_sidecar::appctrl::{decode, encode, CancelReason, ControlMessage, ResultStatus, Risk};
use sotto_sidecar::config::Config;
use sotto_sidecar::error::Code;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::sync::Mutex;

/// A relay-disabled, direct-only configuration for offline testing.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// The same, with a short control-stream deadline so the wedge guard fires fast.
fn offline_config_ctrl_deadline(ms: u64) -> Config {
    Config::parse(&format!(
        "[relay]\nmode = \"disabled\"\n[connect]\nctrl_stream_deadline_ms = {ms}\n"
    ))
    .unwrap()
}

/// Build a sidecar bound to an ephemeral loopback port with a fresh state dir.
async fn build_sidecar(
    role: Role,
    state_dir: &std::path::Path,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    build_sidecar_cfg(role, state_dir, offline_config()).await
}

/// Build a sidecar with an explicit config (for tuning the control-stream deadline).
async fn build_sidecar_cfg(
    role: Role,
    state_dir: &std::path::Path,
    config: Config,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
    let backend: SocketAddr = "127.0.0.1:9".parse().unwrap();
    let key = load_or_create_secret_key(&state_dir.join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&state_dir.join("trust.json")).unwrap(),
    ));
    let sidecar = Sidecar::build(
        role,
        key,
        config,
        Arc::clone(&trust),
        backend,
        Some(bind),
        DATA_ALPN.to_vec(),
        Vec::new(),
    )
    .await
    .unwrap();
    (sidecar, trust)
}

/// Pair two sidecars: each trusts the other's NodeId (stands in for the SAS
/// handshake, exactly as the loopback data-plane tests do).
async fn pair(
    listener: &Arc<Sidecar>,
    listener_trust: &Arc<Mutex<TrustStore>>,
    dialer: &Arc<Sidecar>,
    dialer_trust: &Arc<Mutex<TrustStore>>,
) {
    listener_trust
        .lock()
        .await
        .add(&dialer.node_id(), "phone", "dialer", "test")
        .unwrap();
    dialer_trust
        .lock()
        .await
        .add(&listener.node_id(), "mac", "listener", "test")
        .unwrap();
}

#[tokio::test]
async fn control_stream_relays_typed_frames_both_directions() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
    pair(&listener, &listener_trust, &dialer, &dialer_trust).await;

    let mut accepted = listener
        .take_control_streams()
        .expect("receiver taken once");
    let hint = listener.node_info().node_addr;
    let listener_id = listener.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    // The phone opens the control stream and sends its first frame (caps.report),
    // which establishes the bidirectional stream on the wire.
    let mut dialer_stream = dialer
        .open_control_stream(&listener_id, Some(hint))
        .await
        .expect("control stream opens to a trusted peer");
    let caps = ControlMessage::CapsReport {
        v: 1,
        id: "m0".into(),
        ts: 1.0,
        granted: vec!["sms".into(), "alarms".into()],
        shizuku: true,
    };
    dialer_stream.send_frame(&encode(&caps)).await.unwrap();

    // The listener surfaces the accepted stream, tagged with the verified peer.
    let mut mac_stream = tokio::time::timeout(Duration::from_secs(10), accepted.recv())
        .await
        .expect("a control stream is surfaced")
        .expect("channel open");
    assert_eq!(mac_stream.peer_node_id(), dialer.node_id());

    // The first frame arrives intact and decodes to the phone's caps report.
    let frame = mac_stream.recv_frame().await.unwrap().expect("caps frame");
    assert_eq!(decode(&frame).unwrap(), caps);

    // Mac to phone: a tool.invoke crosses and decodes to the same typed message.
    let invoke = ControlMessage::ToolInvoke {
        v: 1,
        id: "m1".into(),
        turn_id: "turn_1".into(),
        ts: 2.0,
        invocation_id: "call_abc123".into(),
        tool: "send_sms".into(),
        arguments: json!({"to": "+14155550123", "body": "running 10 late"}),
        risk: Risk::High,
        requires_confirmation: true,
        summary: "Send SMS".into(),
    };
    mac_stream.send_frame(&encode(&invoke)).await.unwrap();
    let frame = dialer_stream
        .recv_frame()
        .await
        .unwrap()
        .expect("invoke frame");
    assert_eq!(decode(&frame).unwrap(), invoke);

    // Phone to Mac: the terminal tool.result correlates by the same invocation_id.
    let result = ControlMessage::ToolResult {
        v: 1,
        id: "m2".into(),
        turn_id: "turn_1".into(),
        ts: 3.0,
        invocation_id: "call_abc123".into(),
        status: ResultStatus::Ok,
        output: Some(json!({"delivered": true})),
        error: None,
    };
    dialer_stream.send_frame(&encode(&result)).await.unwrap();
    let frame = mac_stream
        .recv_frame()
        .await
        .unwrap()
        .expect("result frame");
    match decode(&frame).unwrap() {
        ControlMessage::ToolResult {
            invocation_id,
            status,
            ..
        } => {
            assert_eq!(invocation_id, "call_abc123");
            assert_eq!(status, ResultStatus::Ok);
        }
        other => panic!("expected tool.result, got {other:?}"),
    }

    // Either direction may cancel the turn on barge-in.
    let cancel = ControlMessage::TurnCancel {
        v: 1,
        id: "m3".into(),
        turn_id: "turn_1".into(),
        ts: 4.0,
        reason: CancelReason::BargeIn,
    };
    mac_stream.send_frame(&encode(&cancel)).await.unwrap();
    let frame = dialer_stream
        .recv_frame()
        .await
        .unwrap()
        .expect("cancel frame");
    assert_eq!(decode(&frame).unwrap(), cancel);

    // The app-control plane stamps last-seen too (transport spec 5.5). It matters
    // here more than on the data plane: the tool loop keeps this stream attached for
    // hours, so on a quiet day it is the only thing that connects, and a phone that
    // is plainly in use must not read as "never connected".
    let trusted = listener_trust.lock().await;
    let peer = trusted.list()[0];
    assert_eq!(peer.node_id, dialer.node_id());
    assert!(
        peer.last_seen.is_some(),
        "an admitted control connection must record last_seen"
    );
}

#[tokio::test]
async fn unpaired_peer_control_stream_is_rejected_by_allowlist() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, _listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;

    // The dialer trusts the listener, but the listener does NOT trust the dialer.
    dialer_trust
        .lock()
        .await
        .add(&listener.node_id(), "mac", "listener", "test")
        .unwrap();

    let mut accepted = listener
        .take_control_streams()
        .expect("receiver taken once");
    let hint = listener.node_info().node_addr;
    let listener_id = listener.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    // The listener enforces the allowlist before any frame flows and closes with a
    // code the dialer maps to `peer_not_allowed`.
    let outcome = tokio::time::timeout(
        Duration::from_secs(10),
        dialer.open_control_stream(&listener_id, Some(hint)),
    )
    .await
    .expect("rejection should not hang");
    let err = match outcome {
        Ok(_) => panic!("an unpaired peer must be rejected"),
        Err(e) => e,
    };
    assert_eq!(err.code(), Code::PeerNotAllowed);

    // No control stream is surfaced for the rejected peer.
    let surfaced = tokio::time::timeout(Duration::from_millis(500), accepted.recv()).await;
    assert!(
        surfaced.is_err(),
        "listener must not surface an unpaired control stream"
    );
}

#[tokio::test]
async fn dialing_a_revoked_peer_control_stream_reports_peer_revoked() {
    let dialer_dir = tempfile::tempdir().unwrap();
    let other_dir = tempfile::tempdir().unwrap();

    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
    // A second sidecar only to mint a valid NodeId to revoke.
    let (other, _) = build_sidecar(Role::Listen, other_dir.path()).await;
    let peer_id = other.node_id();

    dialer_trust
        .lock()
        .await
        .add(&peer_id, "mac", "listener", "test")
        .unwrap();
    dialer_trust.lock().await.revoke(&peer_id).unwrap();

    let err = match dialer.open_control_stream(&peer_id, None).await {
        Ok(_) => panic!("a revoked peer must be rejected"),
        Err(e) => e,
    };
    assert_eq!(err.code(), Code::PeerRevoked);
}

#[tokio::test]
async fn revoking_a_peer_tears_down_its_live_control_stream() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
    pair(&listener, &listener_trust, &dialer, &dialer_trust).await;

    let mut accepted = listener
        .take_control_streams()
        .expect("receiver taken once");
    let hint = listener.node_info().node_addr;
    let listener_id = listener.node_id();
    let dialer_id = dialer.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    let mut dialer_stream = dialer
        .open_control_stream(&listener_id, Some(hint))
        .await
        .expect("control stream opens");
    // Establish the stream on the wire so the listener registers it as live.
    let caps = ControlMessage::CapsReport {
        v: 1,
        id: "m0".into(),
        ts: 1.0,
        granted: vec![],
        shizuku: false,
    };
    dialer_stream.send_frame(&encode(&caps)).await.unwrap();
    let _mac_stream = tokio::time::timeout(Duration::from_secs(10), accepted.recv())
        .await
        .expect("stream surfaced")
        .expect("channel open");

    // Revoking the peer tears down the live control connection (transport 5.3).
    let (found, torn_down) = listener.revoke_peer(&dialer_id).await.unwrap();
    assert!(found, "the peer was in the trust store");
    assert!(torn_down >= 1, "the live control stream was torn down");

    // The dialer's next read sees the connection closed, not an open stream.
    let after = tokio::time::timeout(Duration::from_secs(10), dialer_stream.recv_frame())
        .await
        .expect("teardown should not hang");
    let ended = matches!(after, Ok(None) | Err(_));
    assert!(ended, "the dialer's control stream must end after revoke");
}

#[tokio::test]
async fn a_control_dialer_that_never_speaks_is_dropped_at_the_deadline() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    // A short control-stream deadline so the wedge guard fires quickly.
    let (listener, listener_trust) = build_sidecar_cfg(
        Role::Listen,
        listener_dir.path(),
        offline_config_ctrl_deadline(300),
    )
    .await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
    pair(&listener, &listener_trust, &dialer, &dialer_trust).await;

    let mut accepted = listener
        .take_control_streams()
        .expect("receiver taken once");
    let hint = listener.node_info().node_addr;
    let listener_id = listener.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    // The dialer opens the control connection and gets the accept ack, but never sends
    // its first frame, so the bidirectional stream is never revealed to the listener.
    // Held so the dialer side of the connection stays open for the duration.
    let _dialer_stream = dialer
        .open_control_stream(&listener_id, Some(hint))
        .await
        .expect("control stream opens to a trusted peer");

    // The listener must drop the silent connection at its deadline (300ms) and never
    // surface a stream, so this recv times out well within the 2s bound.
    let surfaced = tokio::time::timeout(Duration::from_secs(2), accepted.recv()).await;
    assert!(
        surfaced.is_err(),
        "a dialer that never speaks must be dropped at the deadline, not surfaced"
    );
}
