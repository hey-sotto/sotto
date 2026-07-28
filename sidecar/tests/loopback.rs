// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Loopback round-trip integration test (transport spec section 9).
//!
//! Two sidecar instances connect by public key on one host and exchange a message
//! over the local control socket, with the relay disabled so the test needs no
//! external network. A third, unpaired sidecar is rejected by the listener's
//! NodeId allowlist.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, UnixStream};
use tokio::sync::Mutex;

/// Start a trivial echo TCP service and return its bound address.
async fn start_echo() -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            tokio::spawn(async move {
                let mut buf = vec![0u8; 4096];
                loop {
                    match sock.read(&mut buf).await {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            if sock.write_all(&buf[..n]).await.is_err() {
                                break;
                            }
                        }
                    }
                }
            });
        }
    });
    addr
}

/// Start a request/response TCP service that reads a full request to EOF, then
/// writes a fixed reply and closes. This models a backend that frames a request
/// by the client's half-close (the SSE/HTTP shape the tunnel must support).
async fn start_request_response(reply: &'static [u8]) -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            tokio::spawn(async move {
                let mut request = Vec::new();
                if sock.read_to_end(&mut request).await.is_ok() {
                    let _ = sock.write_all(reply).await;
                    let _ = sock.shutdown().await;
                }
            });
        }
    });
    addr
}

/// A relay-disabled, direct-only configuration for offline testing.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// Build a sidecar bound to an ephemeral loopback port with a fresh state dir.
async fn build_sidecar(
    role: Role,
    state_dir: &std::path::Path,
    backend: SocketAddr,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
    build_sidecar_on(role, state_dir, backend, bind, Vec::new()).await
}

/// Build a sidecar bound to `bind`, advertising `public_addrs` as stable direct
/// addresses (the directly-reachable posture, transport spec 6.4).
async fn build_sidecar_on(
    role: Role,
    state_dir: &std::path::Path,
    backend: SocketAddr,
    bind: SocketAddr,
    public_addrs: Vec<SocketAddr>,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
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
        public_addrs,
    )
    .await
    .unwrap();
    (sidecar, trust)
}

/// Reserve a free loopback UDP port so a listener can bind it and advertise it as
/// its stable public address (transport spec 6.4). The probe socket is dropped
/// before the caller rebinds the port.
fn free_loopback_addr() -> SocketAddr {
    let probe = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
    probe.local_addr().unwrap()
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

#[tokio::test]
async fn loopback_round_trip_over_local_socket() {
    let echo = start_echo().await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path(), echo).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), echo).await;

    // Pair: each side trusts the other's NodeId (stands in for the SAS handshake).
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

    let listener_addr = listener.node_info().node_addr;
    let listener_node_id = listener.node_id();

    tokio::spawn(Arc::clone(&listener).run_listener());

    let socket_path = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket_path.clone(), Arc::clone(&dialer)));

    let mut client = connect_retry(&socket_path).await;

    // hello round-trips and reports the dialer's identity.
    client
        .write_all(b"{\"id\":\"1\",\"method\":\"hello\",\"params\":{}}\n")
        .await
        .unwrap();
    let mut reader = BufReader::new(client);
    let mut line = String::new();
    reader.read_line(&mut line).await.unwrap();
    let hello: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(hello["ok"], true);
    assert_eq!(hello["result"]["role"], "dial");
    assert_eq!(hello["result"]["node_id"], dialer.node_id());

    // Open a tunnel to the listener by NodeId, passing its direct addresses as a hint.
    let open = serde_json::json!({
        "id": "2",
        "method": "tunnel.open",
        "params": {
            "node_id": listener_node_id,
            "node_addr": {
                "node_id": listener_node_id,
                "direct_addresses": listener_addr.direct_addresses,
            }
        }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    reader
        .get_mut()
        .write_all(open_line.as_bytes())
        .await
        .unwrap();

    line.clear();
    reader.read_line(&mut line).await.unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], true, "tunnel.open failed: {line}");

    // The socket is now raw passthrough. Send a message and read it back through
    // dialer -> iroh -> listener -> echo backend -> listener -> iroh -> dialer.
    let message = b"ping over the private link\n";
    reader.get_mut().write_all(message).await.unwrap();

    let mut echoed = String::new();
    tokio::time::timeout(Duration::from_secs(10), reader.read_line(&mut echoed))
        .await
        .expect("round trip timed out")
        .unwrap();
    assert_eq!(echoed.as_bytes(), message);

    // Admitting the peer stamped its last-seen, which is what the Devices pane
    // reads to say when a paired phone last used this Mac (transport spec 5.5).
    let trusted = listener_trust.lock().await;
    let peer = trusted.list()[0];
    assert_eq!(peer.node_id, dialer.node_id());
    assert!(
        peer.last_seen.is_some(),
        "an admitted connection must record last_seen"
    );
}

#[tokio::test]
async fn unknown_peer_is_rejected_by_allowlist() {
    let echo = start_echo().await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, _listener_trust) = build_sidecar(Role::Listen, listener_dir.path(), echo).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), echo).await;

    // The dialer trusts the listener, but the listener does NOT trust the dialer.
    dialer_trust
        .lock()
        .await
        .add(&listener.node_id(), "mac", "listener", "test")
        .unwrap();

    let listener_addr = listener.node_info().node_addr;
    let listener_node_id = listener.node_id();

    // Watch the listener's event stream to prove it never announces the tunnel.
    let mut events = listener.subscribe_events();

    tokio::spawn(Arc::clone(&listener).run_listener());

    let socket_path = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket_path.clone(), Arc::clone(&dialer)));

    let client = connect_retry(&socket_path).await;
    let mut reader = BufReader::new(client);

    let open = serde_json::json!({
        "id": "1",
        "method": "tunnel.open",
        "params": {
            "node_id": listener_node_id,
            "node_addr": {
                "node_id": listener_node_id,
                "direct_addresses": listener_addr.direct_addresses,
            }
        }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    reader
        .get_mut()
        .write_all(open_line.as_bytes())
        .await
        .unwrap();

    // The listener enforces the allowlist before any data flows and closes with a
    // code the dialer maps to `peer_not_allowed`, so `tunnel.open` fails outright.
    let mut line = String::new();
    tokio::time::timeout(Duration::from_secs(10), reader.read_line(&mut line))
        .await
        .expect("rejection should not hang")
        .unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], false, "unknown peer must be rejected: {line}");
    assert_eq!(resp["error"]["code"], "peer_not_allowed");

    // No tunnel is bridged, so the listener emits no `tunnel.accepted` event.
    let saw_accept = tokio::time::timeout(Duration::from_millis(500), async {
        while let Ok(line) = events.recv().await {
            if line.contains("tunnel.accepted") {
                return true;
            }
        }
        false
    })
    .await
    .unwrap_or(false);
    assert!(!saw_accept, "listener must not announce an unpaired tunnel");
}

#[tokio::test]
async fn half_close_request_response_completes() {
    let reply = b"HTTP/1.1 200 OK\r\n\r\nbody\n";
    let backend = start_request_response(reply).await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) =
        build_sidecar(Role::Listen, listener_dir.path(), backend).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), backend).await;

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

    let listener_addr = listener.node_info().node_addr;
    let listener_node_id = listener.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    let socket_path = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket_path.clone(), Arc::clone(&dialer)));

    let client = connect_retry(&socket_path).await;
    let (read_half, mut write_half) = client.into_split();
    let mut reader = BufReader::new(read_half);

    let open = serde_json::json!({
        "id": "1",
        "method": "tunnel.open",
        "params": {
            "node_id": listener_node_id,
            "node_addr": {
                "node_id": listener_node_id,
                "direct_addresses": listener_addr.direct_addresses,
            }
        }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    write_half.write_all(open_line.as_bytes()).await.unwrap();

    let mut line = String::new();
    reader.read_line(&mut line).await.unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], true, "tunnel.open failed: {line}");

    // Send the request, then half-close the write side. The backend frames the
    // request by this EOF, so the tunnel must propagate the half-close end to end.
    write_half.write_all(b"GET /health\r\n\r\n").await.unwrap();
    write_half.shutdown().await.unwrap();

    let mut body = Vec::new();
    tokio::time::timeout(Duration::from_secs(10), reader.read_to_end(&mut body))
        .await
        .expect("half-close response timed out")
        .unwrap();
    assert_eq!(body, reply);
}

#[tokio::test]
async fn dialing_a_revoked_peer_reports_peer_revoked() {
    let backend: SocketAddr = "127.0.0.1:9".parse().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();
    let other_dir = tempfile::tempdir().unwrap();

    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), backend).await;
    // A second sidecar only to mint a valid NodeId to revoke.
    let (other, _) = build_sidecar(Role::Listen, other_dir.path(), backend).await;
    let peer_id = other.node_id();

    dialer_trust
        .lock()
        .await
        .add(&peer_id, "mac", "listener", "test")
        .unwrap();
    dialer_trust.lock().await.revoke(&peer_id).unwrap();

    let err = match dialer.open_tunnel(&peer_id, None, None).await {
        Ok(_) => panic!("expected a revoked peer to be rejected"),
        Err(e) => e,
    };
    assert_eq!(err.code(), sotto_sidecar::error::Code::PeerRevoked);
}

/// The directly-reachable posture (transport spec 6.4): a listener advertises a
/// stable public address, the dialer pins that `NodeAddr` (NodeId plus the single
/// advertised direct address), and with the relay disabled the round trip
/// completes over that address alone with no relay rendezvous. The dialer also
/// passes an explicit `alpn` (transport spec 8.3) to prove the param is honored.
#[tokio::test]
async fn directly_reachable_round_trip_over_pinned_public_addr() {
    let echo = start_echo().await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    // Bind the listener to a fixed loopback port and advertise exactly that port
    // as its stable public address, so the pinned address the dialer uses is the
    // one that came out of `SOTTO_IROH_PUBLIC_ADDRS` advertising.
    let public_addr = free_loopback_addr();
    let (listener, listener_trust) = build_sidecar_on(
        Role::Listen,
        listener_dir.path(),
        echo,
        public_addr,
        vec![public_addr],
    )
    .await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), echo).await;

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

    // The advertised address set includes the configured public address.
    let advertised = listener.node_info().node_addr;
    assert!(
        advertised
            .direct_addresses
            .iter()
            .any(|a| a == &public_addr.to_string()),
        "node.info must advertise the configured public address, got {:?}",
        advertised.direct_addresses
    );
    let listener_node_id = listener.node_id();

    tokio::spawn(Arc::clone(&listener).run_listener());

    let socket_path = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket_path.clone(), Arc::clone(&dialer)));

    let mut client = connect_retry(&socket_path).await;

    // Pin only the advertised public address (no relay hint) and pass an explicit
    // matching ALPN. This is the phone reaching a Mac at a fixed address.
    let open = serde_json::json!({
        "id": "1",
        "method": "tunnel.open",
        "params": {
            "node_id": listener_node_id,
            "alpn": String::from_utf8(DATA_ALPN.to_vec()).unwrap(),
            "node_addr": {
                "node_id": listener_node_id,
                "direct_addresses": [public_addr.to_string()],
            }
        }
    });
    let mut open_line = open.to_string();
    open_line.push('\n');
    client.write_all(open_line.as_bytes()).await.unwrap();

    let mut reader = BufReader::new(client);
    let mut line = String::new();
    reader.read_line(&mut line).await.unwrap();
    let resp: serde_json::Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], true, "tunnel.open failed: {line}");
    // Relay disabled and no relay hint: the path is direct with no relay URL.
    assert_eq!(resp["result"]["direct"], true);
    assert!(resp["result"]["relay_url"].is_null());

    let message = b"ping the directly-reachable mac\n";
    reader.get_mut().write_all(message).await.unwrap();
    let mut echoed = String::new();
    tokio::time::timeout(Duration::from_secs(10), reader.read_line(&mut echoed))
        .await
        .expect("round trip timed out")
        .unwrap();
    assert_eq!(echoed.as_bytes(), message);
}

/// An explicit ALPN that does not match the listener's advertised data ALPN must
/// fail to connect, proving `tunnel.open`'s `alpn` param is honored, not ignored
/// (transport spec 8.3).
#[tokio::test]
async fn explicit_mismatched_alpn_fails_to_connect() {
    let echo = start_echo().await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, listener_trust) = build_sidecar(Role::Listen, listener_dir.path(), echo).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), echo).await;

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

    let hint = listener.node_info().node_addr;
    let peer_id = listener.node_id();
    tokio::spawn(Arc::clone(&listener).run_listener());

    // The listener advertises only `sotto/data/1`; a dialer asking for a different
    // ALPN shares no protocol, so the connection cannot form.
    let err = match dialer
        .open_tunnel(&peer_id, Some(hint), Some("sotto/data/999"))
        .await
    {
        Ok(_) => panic!("a mismatched ALPN must not connect"),
        Err(e) => e,
    };
    assert_eq!(err.code(), sotto_sidecar::error::Code::DialFailed);
}
