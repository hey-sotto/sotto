// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Local-socket app-control RPC integration tests (tools.md section 3).
//!
//! Two in-process sidecars stand in for the Mac (listener) and the phone (dialer),
//! driven end to end through their LOCAL NDJSON control sockets: the dialer serves
//! `control.open`, the listener serves `control.attach`, and a length-prefixed
//! appctrl frame crosses verbatim in each direction. The endpoints already frame
//! at their own sockets, so the sidecar relays opaque bytes; a re-frame would
//! prepend a second length prefix and the byte-for-byte assertions would fail.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use sotto_sidecar::appctrl::{encode, ControlMessage, Risk};
use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::Mutex;

/// A relay-disabled, direct-only configuration for offline testing.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// Build a sidecar bound to an ephemeral loopback port with a fresh state dir.
async fn build_sidecar(
    role: Role,
    state_dir: &std::path::Path,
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
        offline_config(),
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
/// handshake, exactly as the loopback and tool-control tests do).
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

/// Connect to a Unix socket, retrying briefly while the server binds.
async fn connect_retry(path: &std::path::Path) -> UnixStream {
    for _ in 0..50 {
        if let Ok(stream) = UnixStream::connect(path).await {
            return stream;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("control socket never became connectable");
}

/// Wrap a payload in one appctrl frame: `[4-byte big-endian length][payload]`.
fn frame(payload: &[u8]) -> Vec<u8> {
    let mut out = (payload.len() as u32).to_be_bytes().to_vec();
    out.extend_from_slice(payload);
    out
}

#[tokio::test]
async fn control_stream_relays_a_frame_verbatim_both_directions() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
    pair(&listener, &listener_trust, &dialer, &dialer_trust).await;

    let listener_addr = listener.node_info().node_addr;
    let listener_id = listener.node_id();
    let dialer_id = dialer.node_id();

    tokio::spawn(Arc::clone(&listener).run_listener());

    let dialer_socket = dialer_dir.path().join("sidecar.sock");
    let listener_socket = listener_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(dialer_socket.clone(), Arc::clone(&dialer)));
    tokio::spawn(control::serve(
        listener_socket.clone(),
        Arc::clone(&listener),
    ));

    // The phone dials the control plane through its local socket.
    let dialer_client = connect_retry(&dialer_socket).await;
    let mut dialer_reader = BufReader::new(dialer_client);
    let open = serde_json::json!({
        "id": "1",
        "method": "control.open",
        "params": {
            "node_id": listener_id,
            "node_addr": {
                "node_id": listener_id,
                "direct_addresses": listener_addr.direct_addresses,
            }
        }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    dialer_reader
        .get_mut()
        .write_all(open_line.as_bytes())
        .await
        .unwrap();

    // The Mac attaches through its local socket; this blocks until the phone's
    // first frame reveals the stream on the wire.
    let listener_client = connect_retry(&listener_socket).await;
    let mut listener_reader = BufReader::new(listener_client);
    listener_reader
        .get_mut()
        .write_all(b"{\"id\":\"2\",\"method\":\"control.attach\",\"params\":{}}\n")
        .await
        .unwrap();

    // control.open answers with `{direct}` before flipping to raw passthrough.
    let mut line = String::new();
    tokio::time::timeout(Duration::from_secs(10), dialer_reader.read_line(&mut line))
        .await
        .expect("control.open should not hang")
        .unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], true, "control.open failed: {line}");
    assert!(resp["result"]["direct"].is_boolean());

    // Phone to Mac: the phone's caps.report is the opening frame that reveals the
    // stream to the listener. Send it length-prefixed, exactly as the endpoint does.
    let caps = ControlMessage::CapsReport {
        v: 1,
        id: "m0".into(),
        ts: 1.0,
        granted: vec!["sms".into(), "alarms".into()],
        shizuku: true,
    };
    let caps_frame = frame(&encode(&caps));
    dialer_reader
        .get_mut()
        .write_all(&caps_frame)
        .await
        .unwrap();

    // control.attach answers only once a real phone stream is surfaced, tagged with
    // the verified dialer NodeId.
    line.clear();
    tokio::time::timeout(
        Duration::from_secs(10),
        listener_reader.read_line(&mut line),
    )
    .await
    .expect("control.attach should surface a stream")
    .unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], true, "control.attach failed: {line}");
    assert_eq!(resp["result"]["node_id"], dialer_id);
    assert!(resp["result"]["direct"].is_boolean());

    // The frame arrives byte-for-byte on the Mac socket. A double length prefix
    // would make these bytes differ, so this is the no-re-framing guard.
    let mut got = vec![0u8; caps_frame.len()];
    tokio::time::timeout(
        Duration::from_secs(10),
        listener_reader.read_exact(&mut got),
    )
    .await
    .expect("frame should cross to the Mac")
    .unwrap();
    assert_eq!(got, caps_frame, "the caps frame must cross verbatim");

    // Mac to phone: a tool.invoke crosses the other direction, also verbatim.
    let invoke = ControlMessage::ToolInvoke {
        v: 1,
        id: "m1".into(),
        turn_id: "turn_1".into(),
        ts: 2.0,
        invocation_id: "call_abc123".into(),
        tool: "send_sms".into(),
        arguments: serde_json::json!({"to": "+14155550123", "body": "running 10 late"}),
        risk: Risk::High,
        requires_confirmation: true,
        summary: "Send SMS".into(),
    };
    let invoke_frame = frame(&encode(&invoke));
    listener_reader
        .get_mut()
        .write_all(&invoke_frame)
        .await
        .unwrap();

    let mut got = vec![0u8; invoke_frame.len()];
    tokio::time::timeout(Duration::from_secs(10), dialer_reader.read_exact(&mut got))
        .await
        .expect("frame should cross to the phone")
        .unwrap();
    assert_eq!(got, invoke_frame, "the invoke frame must cross verbatim");
}

#[tokio::test]
async fn wrong_role_control_method_is_unknown_method() {
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, _listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
    let (dialer, _dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;

    let dialer_socket = dialer_dir.path().join("sidecar.sock");
    let listener_socket = listener_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(dialer_socket.clone(), Arc::clone(&dialer)));
    tokio::spawn(control::serve(
        listener_socket.clone(),
        Arc::clone(&listener),
    ));

    // control.attach is listener-only: on a dialer it is unknown_method.
    let dialer_client = connect_retry(&dialer_socket).await;
    let mut dialer_reader = BufReader::new(dialer_client);
    dialer_reader
        .get_mut()
        .write_all(b"{\"id\":\"1\",\"method\":\"control.attach\",\"params\":{}}\n")
        .await
        .unwrap();
    let mut line = String::new();
    tokio::time::timeout(Duration::from_secs(5), dialer_reader.read_line(&mut line))
        .await
        .expect("wrong-role reply should not hang")
        .unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], false, "control.attach on a dialer must fail");
    assert_eq!(resp["error"]["code"], "unknown_method");

    // control.open is dialer-only: on a listener it is unknown_method.
    let listener_client = connect_retry(&listener_socket).await;
    let mut listener_reader = BufReader::new(listener_client);
    let open = serde_json::json!({
        "id": "2",
        "method": "control.open",
        "params": { "node_id": dialer.node_id() }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    listener_reader
        .get_mut()
        .write_all(open_line.as_bytes())
        .await
        .unwrap();
    line.clear();
    tokio::time::timeout(Duration::from_secs(5), listener_reader.read_line(&mut line))
        .await
        .expect("wrong-role reply should not hang")
        .unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], false, "control.open on a listener must fail");
    assert_eq!(resp["error"]["code"], "unknown_method");
}
