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

// --- The sync ALPN and per-kind attach (tools-over-sync, transport spec 2.6) -----

/// The sync ALPN as the local socket spells it.
const SYNC: &str = "sotto/sync/1";
/// The app-control ALPN as the local socket spells it.
const CTRL: &str = "sotto/ctrl/1";

/// A paired listener and dialer, each serving its local control socket, with the
/// listener's accept loop running.
struct Topology {
    listener: Arc<Sidecar>,
    dialer: Arc<Sidecar>,
    listener_socket: std::path::PathBuf,
    dialer_socket: std::path::PathBuf,
    _dirs: (tempfile::TempDir, tempfile::TempDir),
}

impl Topology {
    async fn paired() -> Self {
        let listener_dir = tempfile::tempdir().unwrap();
        let dialer_dir = tempfile::tempdir().unwrap();
        let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path()).await;
        let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path()).await;
        pair(&listener, &listener_trust, &dialer, &dialer_trust).await;
        tokio::spawn(Arc::clone(&listener).run_listener());
        let listener_socket = listener_dir.path().join("sidecar.sock");
        let dialer_socket = dialer_dir.path().join("sidecar.sock");
        tokio::spawn(control::serve(
            listener_socket.clone(),
            Arc::clone(&listener),
        ));
        tokio::spawn(control::serve(dialer_socket.clone(), Arc::clone(&dialer)));
        Self {
            listener,
            dialer,
            listener_socket,
            dialer_socket,
            _dirs: (listener_dir, dialer_dir),
        }
    }

    /// The listener's dial hint (its loopback direct addresses).
    fn hint(&self) -> serde_json::Value {
        let addr = self.listener.node_info().node_addr;
        serde_json::json!({
            "node_id": self.listener.node_id(),
            "direct_addresses": addr.direct_addresses,
        })
    }

    /// Send `control.attach` on the listener with the given params; the reply is
    /// read by the caller (it arrives only once a stream is surfaced).
    async fn attach(&self, params: serde_json::Value) -> BufReader<UnixStream> {
        let client = connect_retry(&self.listener_socket).await;
        let mut reader = BufReader::new(client);
        send_json(
            &mut reader,
            serde_json::json!({"id": "attach", "method": "control.attach", "params": params}),
        )
        .await;
        reader
    }

    /// Open a sync stream from the phone the way the app does (`tunnel.open` with
    /// an explicit ALPN), then write `opening` so QUIC reveals the stream.
    async fn open_sync(&self, opening: &[u8]) -> BufReader<UnixStream> {
        let client = connect_retry(&self.dialer_socket).await;
        let mut reader = BufReader::new(client);
        send_json(
            &mut reader,
            serde_json::json!({
                "id": "sync",
                "method": "tunnel.open",
                "params": {
                    "node_id": self.listener.node_id(),
                    "node_addr": self.hint(),
                    "alpn": SYNC,
                }
            }),
        )
        .await;
        let resp = read_json(&mut reader, Duration::from_secs(10)).await;
        assert_eq!(
            resp["ok"], true,
            "tunnel.open on the sync ALPN failed: {resp}"
        );
        reader.get_mut().write_all(opening).await.unwrap();
        reader
    }

    /// Open an app-control stream from the phone, then write `opening` so QUIC
    /// reveals the stream.
    async fn open_ctrl(&self, opening: &[u8]) -> BufReader<UnixStream> {
        let client = connect_retry(&self.dialer_socket).await;
        let mut reader = BufReader::new(client);
        send_json(
            &mut reader,
            serde_json::json!({
                "id": "ctrl",
                "method": "control.open",
                "params": {"node_id": self.listener.node_id(), "node_addr": self.hint()}
            }),
        )
        .await;
        let resp = read_json(&mut reader, Duration::from_secs(10)).await;
        assert_eq!(resp["ok"], true, "control.open failed: {resp}");
        reader.get_mut().write_all(opening).await.unwrap();
        reader
    }
}

/// Write one NDJSON request line.
async fn send_json(reader: &mut BufReader<UnixStream>, value: serde_json::Value) {
    let mut line = value.to_string();
    line.push('\n');
    reader.get_mut().write_all(line.as_bytes()).await.unwrap();
}

/// Read one NDJSON line, failing the test if none arrives within `within`.
async fn read_json(reader: &mut BufReader<UnixStream>, within: Duration) -> serde_json::Value {
    let mut line = String::new();
    tokio::time::timeout(within, reader.read_line(&mut line))
        .await
        .expect("a reply line should arrive")
        .unwrap();
    serde_json::from_str(line.trim_end()).unwrap_or_else(|e| panic!("bad line {line:?}: {e}"))
}

/// Assert nothing at all arrives on `reader` within `window`: no reply line and no
/// passthrough byte.
async fn assert_silent(reader: &mut BufReader<UnixStream>, window: Duration, what: &str) {
    let mut byte = [0u8; 1];
    let got = tokio::time::timeout(window, reader.read(&mut byte)).await;
    match got {
        Err(_) => {}
        Ok(Ok(0)) => panic!("{what}: the socket closed instead of waiting"),
        Ok(Ok(_)) => panic!("{what}: a byte arrived that must not have"),
        Ok(Err(e)) => panic!("{what}: read failed: {e}"),
    }
}

/// Read exactly `expected.len()` bytes and assert they match.
async fn expect_bytes(reader: &mut BufReader<UnixStream>, expected: &[u8], what: &str) {
    let mut got = vec![0u8; expected.len()];
    tokio::time::timeout(Duration::from_secs(10), reader.read_exact(&mut got))
        .await
        .unwrap_or_else(|_| panic!("{what}: bytes never arrived"))
        .unwrap();
    assert_eq!(got, expected, "{what}: bytes must cross verbatim");
}

#[tokio::test]
async fn attach_with_sync_alpn_receives_only_sync_streams() {
    let topo = Topology::paired().await;

    // A sync consumer is waiting before any phone stream exists.
    let mut sync_attach = topo.attach(serde_json::json!({"alpn": SYNC})).await;

    // A control stream arrives first. It must not reach the sync consumer.
    let caps = frame(b"caps.report");
    let _ctrl_phone = topo.open_ctrl(&caps).await;
    assert_silent(
        &mut sync_attach,
        Duration::from_millis(800),
        "a ctrl stream reached the sync consumer",
    )
    .await;

    // A sync stream arrives. The sync consumer gets it, tagged with the verified
    // NodeId and the ALPN it was attached for, and bytes cross verbatim both ways.
    let hello = b"\x00\x00\x00\x05hello";
    let mut sync_phone = topo.open_sync(hello).await;
    let resp = read_json(&mut sync_attach, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "sync attach failed: {resp}");
    assert_eq!(resp["result"]["node_id"], topo.dialer.node_id());
    assert_eq!(resp["result"]["alpn"], SYNC);
    assert!(resp["result"]["direct"].is_boolean());
    expect_bytes(&mut sync_attach, hello, "phone to Mac on sync").await;
    let ack = b"\x00\x00\x00\x09hello_ack";
    sync_attach.get_mut().write_all(ack).await.unwrap();
    expect_bytes(&mut sync_phone, ack, "Mac to phone on sync").await;

    // The control stream was left queued for a control consumer, not consumed.
    let mut ctrl_attach = topo.attach(serde_json::json!({})).await;
    let resp = read_json(&mut ctrl_attach, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "ctrl attach failed: {resp}");
    assert_eq!(resp["result"]["alpn"], CTRL);
    expect_bytes(&mut ctrl_attach, &caps, "the queued ctrl stream").await;
}

#[tokio::test]
async fn attach_with_ctrl_alpn_receives_only_ctrl_streams() {
    let topo = Topology::paired().await;

    let mut ctrl_attach = topo.attach(serde_json::json!({"alpn": CTRL})).await;

    // A sync stream arrives first. It must not reach the control consumer.
    let hello = b"\x00\x00\x00\x05hello";
    let _sync_phone = topo.open_sync(hello).await;
    assert_silent(
        &mut ctrl_attach,
        Duration::from_millis(800),
        "a sync stream reached the ctrl consumer",
    )
    .await;

    // A control stream arrives and reaches the control consumer.
    let caps = frame(b"caps.report");
    let _ctrl_phone = topo.open_ctrl(&caps).await;
    let resp = read_json(&mut ctrl_attach, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "ctrl attach failed: {resp}");
    assert_eq!(resp["result"]["alpn"], CTRL);
    expect_bytes(&mut ctrl_attach, &caps, "phone to Mac on ctrl").await;

    // The sync stream was left queued for a sync consumer.
    let mut sync_attach = topo.attach(serde_json::json!({"alpn": SYNC})).await;
    let resp = read_json(&mut sync_attach, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "sync attach failed: {resp}");
    assert_eq!(resp["result"]["alpn"], SYNC);
    expect_bytes(&mut sync_attach, hello, "the queued sync stream").await;
}

#[tokio::test]
async fn attach_without_alpn_is_ctrl() {
    let topo = Topology::paired().await;

    // An attach that names no ALPN, first with an empty params object and then with
    // no params at all, is the app-control plane exactly as before the sync ALPN.
    let mut empty_params = topo.attach(serde_json::json!({})).await;
    let first = frame(b"first");
    let _first_phone = topo.open_ctrl(&first).await;
    let resp = read_json(&mut empty_params, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "attach with empty params failed: {resp}");
    assert_eq!(resp["result"]["alpn"], CTRL);
    expect_bytes(
        &mut empty_params,
        &first,
        "a ctrl stream on an empty attach",
    )
    .await;

    let client = connect_retry(&topo.listener_socket).await;
    let mut no_params = BufReader::new(client);
    no_params
        .get_mut()
        .write_all(b"{\"id\":\"bare\",\"method\":\"control.attach\"}\n")
        .await
        .unwrap();
    let second = frame(b"second");
    let _second_phone = topo.open_ctrl(&second).await;
    let resp = read_json(&mut no_params, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "attach with no params failed: {resp}");
    assert_eq!(resp["result"]["alpn"], CTRL);
    expect_bytes(&mut no_params, &second, "a ctrl stream on a bare attach").await;
}

#[tokio::test]
async fn attach_with_another_alpn_is_bad_params() {
    let topo = Topology::paired().await;
    for alpn in [
        serde_json::json!("sotto/data/1"),
        serde_json::json!("sotto/pair/1"),
        serde_json::json!(""),
        serde_json::json!(7),
    ] {
        let mut attach = topo.attach(serde_json::json!({"alpn": alpn})).await;
        let resp = read_json(&mut attach, Duration::from_secs(5)).await;
        assert_eq!(resp["ok"], false, "attach with alpn {alpn} must fail");
        assert_eq!(resp["error"]["code"], "bad_params", "alpn {alpn}: {resp}");
    }
}

#[tokio::test]
async fn abandoned_attach_does_not_consume_next_stream() {
    let topo = Topology::paired().await;

    for alpn in [CTRL, SYNC] {
        // A local consumer attaches, then gives up and closes its socket while the
        // sidecar is still waiting for a phone stream (the orchestrator's attach
        // timeout does exactly this).
        let abandoned = topo.attach(serde_json::json!({"alpn": alpn})).await;
        tokio::time::sleep(Duration::from_millis(200)).await;
        drop(abandoned);
        tokio::time::sleep(Duration::from_millis(200)).await;

        // A fresh consumer attaches, and the next phone stream must reach it rather
        // than the abandoned waiter.
        let mut fresh = topo.attach(serde_json::json!({"alpn": alpn})).await;
        let opening = frame(alpn.as_bytes());
        let _phone = if alpn == SYNC {
            topo.open_sync(&opening).await
        } else {
            topo.open_ctrl(&opening).await
        };
        let resp = read_json(&mut fresh, Duration::from_secs(10)).await;
        assert_eq!(resp["ok"], true, "{alpn}: fresh attach failed: {resp}");
        assert_eq!(resp["result"]["alpn"], alpn);
        expect_bytes(&mut fresh, &opening, "the stream after an abandoned attach").await;
    }
}

/// Read the dialer's `status.active_tunnels` over a fresh control connection.
async fn dialer_active_tunnels(topo: &Topology) -> u64 {
    let mut reader = BufReader::new(connect_retry(&topo.dialer_socket).await);
    send_json(
        &mut reader,
        serde_json::json!({"id": "s", "method": "status", "params": {}}),
    )
    .await;
    let resp = read_json(&mut reader, Duration::from_secs(5)).await;
    assert_eq!(resp["ok"], true, "status failed: {resp}");
    resp["result"]["active_tunnels"].as_u64().unwrap()
}

#[tokio::test]
async fn a_sync_stream_is_not_counted_as_a_data_tunnel() {
    let topo = Topology::paired().await;
    assert_eq!(dialer_active_tunnels(&topo).await, 0);

    // A live sync stream opened through tunnel.open is not a data tunnel, so the
    // gauge the status surface reports stays at zero.
    let _sync = topo.open_sync(&frame(b"hello")).await;
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!(
        dialer_active_tunnels(&topo).await,
        0,
        "a sync stream must not count as an active data tunnel"
    );

    // Positive control: a data tunnel on the default ALPN does count.
    let mut data = BufReader::new(connect_retry(&topo.dialer_socket).await);
    send_json(
        &mut data,
        serde_json::json!({
            "id": "data",
            "method": "tunnel.open",
            "params": {"node_id": topo.listener.node_id(), "node_addr": topo.hint()}
        }),
    )
    .await;
    let resp = read_json(&mut data, Duration::from_secs(10)).await;
    assert_eq!(resp["ok"], true, "data tunnel.open failed: {resp}");
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!(dialer_active_tunnels(&topo).await, 1);
}
