// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Security invariants the transport rests on (transport spec sections 1, 5.2,
//! 6.3, and the connectivity smoke test in section 9, steps 3 and 8).
//!
//! This is a lock-down suite for issue #16: it adds no transport behavior, it
//! pins the enforcement built in earlier transport issues so a regression cannot
//! quietly open an inbound port or let a rejected peer's bytes reach the
//! orchestrator. It exercises the two socket-level invariants of the default,
//! non-directly-reachable posture (no explicit public addresses):
//!
//! 1. The listener binds no internet-facing port. A connection scan of the host
//!    finds no accepting TCP listener, only loopback and the Unix domain socket;
//!    the relay connection is strictly outbound (spec 6.3).
//! 2. The allowlist check runs before any bytes reach the orchestrator: an
//!    unpaired peer is refused with `peer_not_allowed`, emits no `tunnel.accepted`
//!    event, and delivers zero bytes to the loopback backend (spec 5.2).
//!
//! The QUIC endpoint's UDP socket binds all interfaces by design (spec 6.3) so
//! relay-brokered and hole-punched connections can arrive; every inbound QUIC
//! connection is then gated by the NodeId allowlist. The no-public-port invariant
//! is therefore about accepting TCP listeners, which is what these tests scope to.
//! That allowlist gate on the UDP surface is covered by criteria 3 and 4 below and
//! by tests/loopback.rs, so the two properties together lock the whole invariant.
//!
//! Relay mode is orthogonal to the inbound-listener invariant: in every mode the
//! sidecar binds only a UDP endpoint plus the Unix socket and opens no inbound TCP
//! listener; the relay is always an outbound dial when enabled. So the socket-scan
//! tests force `relay.mode = "disabled"` to run hermetically with no external
//! network (acceptance criterion 6), which is the same posture tests/loopback.rs
//! and tests/pairing.rs use. Revocation teardown (smoke-test step 8) and the base
//! allowlist rejection (step 3) are additionally locked down by tests/pairing.rs
//! and tests/loopback.rs.

use std::net::{IpAddr, SocketAddr};
use std::os::unix::fs::FileTypeExt;
use std::path::Path;
use std::process::{Child, Command};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, UnixStream};
use tokio::sync::Mutex;

// --- No-public-port invariants (acceptance criteria 1 and 2) -----------------

/// The built sidecar binary; Cargo provides this path to integration tests.
const SIDECAR_BIN: &str = env!("CARGO_BIN_EXE_sotto-sidecar");

/// A spawned sidecar child, killed when the guard drops so a failing assertion
/// never leaks the process.
struct ChildGuard(Child);

impl Drop for ChildGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// Spawn `sotto-sidecar listen` in the non-directly-reachable posture (no explicit
/// public addresses), returning the guard and the child PID.
///
/// This is the posture the no-public-endpoint invariant describes (transport spec
/// 6.3): the sidecar never accepts an unsolicited inbound connection. The relay is
/// disabled so the process binds and runs with no external network (acceptance
/// criterion 6); relay mode does not change whether an inbound TCP listener exists.
/// This waits until the control socket appears, which happens once the endpoint is
/// bound and the control server is serving.
fn spawn_listener(state_dir: &Path) -> (ChildGuard, u32) {
    let socket = state_dir.join("sidecar.sock");
    let config = state_dir.join("relay-disabled.toml");
    std::fs::write(&config, "[relay]\nmode = \"disabled\"\n").unwrap();
    let child = Command::new(SIDECAR_BIN)
        .arg("listen")
        .arg("--socket")
        .arg(&socket)
        .arg("--state-dir")
        .arg(state_dir)
        .arg("--config")
        .arg(&config)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .expect("spawn sotto-sidecar listen");
    let pid = child.id();
    let guard = ChildGuard(child);

    let deadline = Instant::now() + Duration::from_secs(20);
    while Instant::now() < deadline {
        if socket.exists() {
            return (guard, pid);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("the sidecar control socket never appeared");
}

/// Enumerate the internet sockets `pid` owns via `lsof`.
///
/// `lsof` lives on the PATH on the CI runners and under `/usr/sbin` on macOS, so
/// try the common locations. A security invariant must fail loudly rather than
/// skip, so an absent `lsof` panics.
fn lsof_internet_sockets(pid: u32) -> String {
    let candidates = ["lsof", "/usr/bin/lsof", "/usr/sbin/lsof", "/bin/lsof"];
    for prog in candidates {
        if let Ok(output) = Command::new(prog)
            .args(["-nP", "-p", &pid.to_string(), "-a", "-i"])
            .output()
        {
            return String::from_utf8_lossy(&output.stdout).into_owned();
        }
    }
    panic!("lsof is required for the socket-enumeration security test but was not found");
}

/// The local bind address of every TCP socket in LISTEN state that `pid` owns.
///
/// Outbound connections (the relay path) are in SYN_SENT or ESTABLISHED state, not
/// LISTEN, so they are excluded: only a socket a scanner could connect to counts.
fn tcp_listen_addrs(pid: u32) -> Vec<String> {
    lsof_internet_sockets(pid)
        .lines()
        .filter(|line| line.contains("(LISTEN)"))
        // In an lsof line the state "(LISTEN)" is the last field and the local
        // address is the token right before it.
        .filter_map(|line| line.split_whitespace().rev().nth(1).map(str::to_string))
        .collect()
}

/// The number of UDP sockets `pid` owns, used as a positive control: the iroh
/// endpoint always binds at least one, so a zero count means the enumeration did
/// not observe the process (wrong PID, lsof failure) and an empty TCP-listener
/// result would be a measurement miss rather than a genuine absence.
fn udp_socket_count(pid: u32) -> usize {
    lsof_internet_sockets(pid)
        .lines()
        .filter(|line| line.contains(" UDP "))
        .count()
}

/// Whether an lsof local address (`host:port`, with IPv6 hosts bracketed as
/// `[::1]:port`) binds a loopback interface. A wildcard (`*`) or any routable
/// address is not loopback; all of `127.0.0.0/8` and `::1` are.
fn is_loopback_addr(addr: &str) -> bool {
    let host = match addr.strip_prefix('[') {
        Some(rest) => rest.split(']').next().unwrap_or(""),
        None => addr.rsplit_once(':').map(|(h, _)| h).unwrap_or(addr),
    };
    host.parse::<IpAddr>()
        .map(|ip| ip.is_loopback())
        .unwrap_or(false)
}

#[test]
fn listener_binds_no_non_loopback_tcp_listener() {
    let dir = tempfile::tempdir().unwrap();
    let (guard, pid) = spawn_listener(dir.path());

    // Positive control: the enumeration observed the running sidecar, so an empty
    // TCP-listener result below is a genuine absence, not a measurement miss.
    assert!(
        udp_socket_count(pid) >= 1,
        "lsof should observe the sidecar's bound UDP endpoint"
    );

    // Every listening socket the sidecar owns must be either a loopback TCP
    // listener or the Unix domain control socket; no 0.0.0.0 or [::] TCP bind may
    // exist (transport spec 6.3).
    for addr in tcp_listen_addrs(pid) {
        assert!(
            is_loopback_addr(&addr),
            "sidecar opened a non-loopback TCP listener at {addr}; the Mac must \
             expose no internet-facing port (transport spec 6.3)"
        );
    }

    // The control channel is a Unix domain socket, not a TCP port.
    let meta =
        std::fs::metadata(dir.path().join("sidecar.sock")).expect("control socket should exist");
    assert!(
        meta.file_type().is_socket(),
        "the control channel must be a Unix domain socket"
    );

    drop(guard);
}

#[test]
fn listener_relay_posture_is_outbound_only() {
    let dir = tempfile::tempdir().unwrap();
    let (guard, pid) = spawn_listener(dir.path());

    // Positive control: the enumeration observed the running sidecar, so an empty
    // inbound-listener result below is a genuine absence, not a measurement miss.
    assert!(
        udp_socket_count(pid) >= 1,
        "lsof should observe the sidecar's bound UDP endpoint"
    );

    // A connection scan of the host's external interfaces sees only accepting TCP
    // listeners. The relay connection is outbound (the Mac dials the relay and
    // holds it open, transport spec 1 and 6.3), so no such listener may exist on a
    // non-loopback interface for a scan to reach.
    let inbound: Vec<String> = tcp_listen_addrs(pid)
        .into_iter()
        .filter(|addr| !is_loopback_addr(addr))
        .collect();
    assert!(
        inbound.is_empty(),
        "a connection scan found inbound TCP listeners {inbound:?}; the relay path \
         must be outbound only, with nothing to connect to (transport spec 1, 6.3)"
    );

    drop(guard);
}

// --- Allowlist runs before the orchestrator (acceptance criteria 3 and 4) ----

/// A relay-disabled, direct-only configuration so the allowlist tests dial over
/// loopback with no external network, matching tests/loopback.rs.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// Build a sidecar bound to loopback with a fresh state dir.
async fn build_sidecar(
    role: Role,
    state_dir: &Path,
    backend: SocketAddr,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let key = load_or_create_secret_key(&state_dir.join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&state_dir.join("trust.json")).unwrap(),
    ));
    let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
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

/// Connect to a Unix socket, retrying briefly while the server binds.
async fn connect_retry(path: &Path) -> UnixStream {
    for _ in 0..50 {
        if let Ok(stream) = UnixStream::connect(path).await {
            return stream;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("control socket never became connectable");
}

/// A loopback backend that counts the connections and bytes it receives, standing
/// in for the orchestrator's HTTP server at 127.0.0.1:8000. It binds an ephemeral
/// loopback port so the test is hermetic; the invariant is address-independent.
struct BackendProbe {
    addr: SocketAddr,
    conns: Arc<AtomicUsize>,
    bytes: Arc<AtomicUsize>,
}

async fn start_counting_backend() -> BackendProbe {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let conns = Arc::new(AtomicUsize::new(0));
    let bytes = Arc::new(AtomicUsize::new(0));
    let conns_task = Arc::clone(&conns);
    let bytes_task = Arc::clone(&bytes);
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            conns_task.fetch_add(1, Ordering::SeqCst);
            let bytes_conn = Arc::clone(&bytes_task);
            tokio::spawn(async move {
                let mut buf = [0u8; 4096];
                loop {
                    match sock.read(&mut buf).await {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            bytes_conn.fetch_add(n, Ordering::SeqCst);
                        }
                    }
                }
            });
        }
    });
    BackendProbe { addr, conns, bytes }
}

#[tokio::test]
async fn rejected_peer_reaches_the_backend_with_zero_bytes() {
    let backend = start_counting_backend().await;
    let listener_dir = tempfile::tempdir().unwrap();
    let dialer_dir = tempfile::tempdir().unwrap();

    let (listener, _listener_trust) =
        build_sidecar(Role::Listen, listener_dir.path(), backend.addr).await;
    let (dialer, dialer_trust) = build_sidecar(Role::Dial, dialer_dir.path(), backend.addr).await;

    // The dialer trusts the listener so its dial reaches it, but the listener does
    // not trust the dialer: this is the unpaired third peer of smoke-test step 3.
    dialer_trust
        .lock()
        .await
        .add(&listener.node_id(), "mac", "listener", "test")
        .unwrap();

    let listener_addr = listener.node_info().node_addr;
    let listener_node_id = listener.node_id();
    let mut events = listener.subscribe_events();

    tokio::spawn(Arc::clone(&listener).run_listener());
    let socket_path = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket_path.clone(), Arc::clone(&dialer)));

    let client = connect_retry(&socket_path).await;
    let mut reader = BufReader::new(client);
    let open = json!({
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
    let resp: Value = serde_json::from_str(line.trim_end()).unwrap();
    assert_eq!(resp["ok"], false, "unpaired peer must be rejected: {line}");
    assert_eq!(resp["error"]["code"], "peer_not_allowed");

    // Give any erroneous bridge a chance to connect before asserting none did.
    tokio::time::sleep(Duration::from_millis(300)).await;

    // The allowlist check runs before the orchestrator is dialed, so a rejected
    // peer reaches the loopback backend with zero connections and zero bytes
    // (transport spec 5.2).
    assert_eq!(
        backend.conns.load(Ordering::SeqCst),
        0,
        "the allowlist must reject before the orchestrator is dialed"
    );
    assert_eq!(
        backend.bytes.load(Ordering::SeqCst),
        0,
        "no bytes from a rejected peer may reach the orchestrator"
    );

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
    assert!(
        !saw_accept,
        "listener must not announce a tunnel for an unpaired peer"
    );
}
