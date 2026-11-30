// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Pairing and trust integration tests (transport spec sections 4 and 5).
//!
//! Two (or three) in-process sidecars pair over loopback with the relay disabled,
//! so the QR-ticket plus SAS handshake, the single-use offer window, allowlist
//! enforcement, the on-disk trust store, and revocation teardown all run with no
//! external network. These mirror smoke-test steps 2, 3, and 8 in section 9.

use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::pair::Ticket;
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tempfile::TempDir;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::UnixStream;
use tokio::sync::Mutex;

/// A relay-disabled, direct-only configuration for offline testing.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// A sidecar plus the handles a test needs to drive and inspect it.
struct Node {
    sidecar: Arc<Sidecar>,
    trust: Arc<Mutex<TrustStore>>,
    dir: TempDir,
}

impl Node {
    fn trust_path(&self) -> std::path::PathBuf {
        self.dir.path().join("trust.json")
    }
}

/// Build a sidecar bound to loopback with a fresh state dir. The backend address
/// is unused by pairing; a discard port keeps data bridging harmless.
async fn build_node(role: Role) -> Node {
    let dir = tempfile::tempdir().unwrap();
    let backend: SocketAddr = "127.0.0.1:9".parse().unwrap();
    let key = load_or_create_secret_key(&dir.path().join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&dir.path().join("trust.json")).unwrap(),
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
    Node {
        sidecar,
        trust,
        dir,
    }
}

/// A control-socket client that speaks the NDJSON control protocol and can tell
/// responses apart from unsolicited events.
struct Client {
    reader: BufReader<OwnedReadHalf>,
    writer: OwnedWriteHalf,
}

impl Client {
    /// Serve `sidecar` on a socket in `dir` and connect to it.
    async fn connect(sidecar: &Arc<Sidecar>, dir: &Path) -> Self {
        let socket_path = dir.join(format!("sidecar-{}.sock", rand_suffix(sidecar)));
        tokio::spawn(control::serve(socket_path.clone(), Arc::clone(sidecar)));
        for _ in 0..50 {
            if let Ok(stream) = UnixStream::connect(&socket_path).await {
                let (read_half, writer) = stream.into_split();
                return Self {
                    reader: BufReader::new(read_half),
                    writer,
                };
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        panic!("control socket never became connectable");
    }

    /// Send one control request.
    async fn send(&mut self, req: Value) {
        let mut line = req.to_string();
        line.push('\n');
        self.writer.write_all(line.as_bytes()).await.unwrap();
    }

    /// Read one JSON line (a response or an event).
    async fn recv(&mut self) -> Value {
        let mut line = String::new();
        tokio::time::timeout(Duration::from_secs(10), self.reader.read_line(&mut line))
            .await
            .expect("control read timed out")
            .unwrap();
        assert!(!line.is_empty(), "control socket closed unexpectedly");
        serde_json::from_str(line.trim_end()).unwrap()
    }

    /// Read until the response with `id` arrives, skipping events.
    async fn response(&mut self, id: &str) -> Value {
        loop {
            let v = self.recv().await;
            if v["id"] == id {
                return v;
            }
        }
    }

    /// Read until the named event arrives, skipping responses.
    async fn event(&mut self, name: &str) -> Value {
        loop {
            let v = self.recv().await;
            if v["event"] == name {
                return v;
            }
        }
    }
}

/// A per-sidecar suffix so concurrent tests do not collide on socket names.
fn rand_suffix(sidecar: &Arc<Sidecar>) -> String {
    sidecar.node_id().chars().take(8).collect()
}

/// Drive an offer/accept to the point where both sides have shown the SAS.
/// Returns `(listener client, dialer client, ticket, digits)`.
async fn drive_to_sas(listener: &Node, dialer: &Node) -> (Client, Client, Value, String) {
    tokio::spawn(Arc::clone(&listener.sidecar).run_listener());
    let mut lc = Client::connect(&listener.sidecar, listener.dir.path()).await;
    let mut dc = Client::connect(&dialer.sidecar, dialer.dir.path()).await;

    lc.send(json!({"id":"offer","method":"pair.offer","params":{"label":"Pixel 8"}}))
        .await;
    let offer = lc.response("offer").await;
    assert_eq!(offer["ok"], true, "pair.offer failed: {offer}");
    assert_eq!(offer["result"]["window_s"], 120, "default window is 120s");
    let ticket = offer["result"]["ticket"].clone();

    dc.send(
        json!({"id":"accept","method":"pair.accept","params":{"ticket":ticket,"label":"Mac mini"}}),
    )
    .await;
    let accept = dc.response("accept").await;
    assert_eq!(accept["ok"], true, "pair.accept failed: {accept}");
    let dialer_digits = accept["result"]["sas"].as_str().unwrap().to_string();

    // Both sides announce the SAS; the whole point is that the digits match.
    let dialer_event = dc.event("pairing.sas").await;
    let listener_event = lc.event("pairing.sas").await;
    assert_eq!(dialer_event["data"]["digits"], dialer_digits);
    assert_eq!(
        listener_event["data"]["digits"], dialer_digits,
        "both ends must derive identical SAS digits"
    );

    (lc, dc, ticket, dialer_digits)
}

#[tokio::test]
async fn pairing_confirms_and_trusts_both_ends() {
    let listener = build_node(Role::Listen).await;
    let dialer = build_node(Role::Dial).await;
    let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;

    // Confirm on both sides; each commits the other's NodeId.
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    dc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    let lr = lc.response("c").await;
    let dr = dc.response("c").await;
    assert_eq!(lr["ok"], true, "listener confirm failed: {lr}");
    assert_eq!(dr["ok"], true, "dialer confirm failed: {dr}");
    assert_eq!(lr["result"]["trusted_node_id"], dialer.sidecar.node_id());
    assert_eq!(dr["result"]["trusted_node_id"], listener.sidecar.node_id());

    // Each side's trust store now lists the other, not revoked.
    assert_trusts(&listener, &dialer.sidecar.node_id(), "dialer").await;
    assert_trusts(&dialer, &listener.sidecar.node_id(), "listener").await;
}

/// Trust must land on **both** sides or neither, every time.
///
/// The confirm exchange is symmetric, so whichever side finishes first used to
/// close the connection out from under the other's pending read of the decision
/// byte, committing trust on one end only. That leaves the user paired on one
/// device and erroring on the other, with the two trust stores disagreeing. The
/// race is timing-dependent, so this repeats the handshake with fresh nodes and
/// asserts the outcome is symmetric on every round. The pre-fix code lost the
/// race often enough (roughly one round in six) that this many rounds catch a
/// reintroduction with better than 99% probability; each round closes its
/// endpoints so the repetition does not pile up live iroh nodes.
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn confirm_commits_trust_on_both_sides_every_time() {
    for round in 0..24 {
        let listener = build_node(Role::Listen).await;
        let dialer = build_node(Role::Dial).await;
        let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;

        lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
            .await;
        dc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
            .await;
        let lr = lc.response("c").await;
        let dr = dc.response("c").await;

        assert_eq!(
            lr["ok"], true,
            "round {round}: listener confirm failed: {lr}"
        );
        assert_eq!(dr["ok"], true, "round {round}: dialer confirm failed: {dr}");
        assert_trusts(&listener, &dialer.sidecar.node_id(), "dialer").await;
        assert_trusts(&dialer, &listener.sidecar.node_id(), "listener").await;

        listener.sidecar.shutdown().await;
        dialer.sidecar.shutdown().await;
    }
}

#[tokio::test]
async fn status_reports_bound_and_relay_connected() {
    // The status result must carry the endpoint-health fields the contract lists
    // (transport spec 2.6): a real `bound` reflecting an open local socket and a
    // `relay_connected` flag. With the relay disabled, no home relay connects, so
    // the field is present and false rather than absent.
    let listener = build_node(Role::Listen).await;
    let mut lc = Client::connect(&listener.sidecar, listener.dir.path()).await;

    lc.send(json!({"id":"s","method":"status","params":{}}))
        .await;
    let status = lc.response("s").await;

    assert_eq!(status["ok"], true, "status failed: {status}");
    assert_eq!(
        status["result"]["bound"], true,
        "an endpoint bound to loopback reports bound"
    );
    assert_eq!(
        status["result"]["relay_connected"], false,
        "relay disabled means no home relay is connected"
    );
}

/// Assert `node` trusts `peer_id` with the given role and no revocation.
async fn assert_trusts(node: &Node, peer_id: &str, role: &str) {
    let store = node.trust.lock().await;
    let peers = store.list();
    let peer = peers
        .iter()
        .find(|p| p.node_id == peer_id)
        .expect("peer is trusted");
    assert!(!peer.revoked);
    assert_eq!(peer.role, role);
    assert_eq!(peer.added_via, "pair-sas-v1");
}

#[tokio::test]
async fn trust_store_on_disk_matches_spec() {
    let listener = build_node(Role::Listen).await;
    let dialer = build_node(Role::Dial).await;
    let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    dc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    lc.response("c").await;
    dc.response("c").await;

    // The listener's trust file is a versioned JSON document (transport spec 5.1).
    let text = std::fs::read_to_string(listener.trust_path()).unwrap();
    let doc: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(doc["version"], 1);
    let peers = doc["peers"].as_array().unwrap();
    assert_eq!(peers.len(), 1);
    let peer = &peers[0];
    assert_eq!(peer["node_id"], dialer.sidecar.node_id());
    assert_eq!(peer["label"], "Pixel 8");
    assert_eq!(peer["role"], "dialer");
    assert_eq!(peer["added_via"], "pair-sas-v1");
    assert_eq!(peer["revoked"], false);
    assert!(peer["revoked_at"].is_null());
    assert!(peer["added_at"].is_i64());

    // Mode 0600 (transport spec 5.1).
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(listener.trust_path())
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
    }
}

#[tokio::test]
async fn mismatch_confirm_aborts_and_trusts_nobody() {
    let listener = build_node(Role::Listen).await;
    let dialer = build_node(Role::Dial).await;
    let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;

    // The dialer's human says the digits did not match; the listener said match.
    dc.send(json!({"id":"c","method":"pair.confirm","params":{"match":false}}))
        .await;
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    let listener_resp = lc.response("c").await;
    dc.response("c").await;

    assert_eq!(listener_resp["ok"], false);
    assert_eq!(
        listener_resp["error"]["code"], "pairing_mismatch",
        "the peer's pending confirm must fail on mismatch"
    );

    // Nothing was added to either trust store.
    assert!(listener.trust.lock().await.list().is_empty());
    assert!(dialer.trust.lock().await.list().is_empty());
}

#[tokio::test]
async fn cancel_aborts_the_peers_pending_confirm() {
    let listener = build_node(Role::Listen).await;
    let dialer = build_node(Role::Dial).await;
    let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;

    // The dialer cancels; the listener's pending confirm must fail.
    dc.send(json!({"id":"x","method":"pair.cancel","params":{}}))
        .await;
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    let listener_resp = lc.response("c").await;
    assert_eq!(listener_resp["error"]["code"], "pairing_mismatch");

    assert!(listener.trust.lock().await.list().is_empty());
    assert!(dialer.trust.lock().await.list().is_empty());
}

#[tokio::test]
async fn silent_peer_bounds_a_confirm_with_pairing_expired() {
    let listener = build_node(Role::Listen).await;
    let dialer = build_node(Role::Dial).await;
    // The bound is read when the exchange starts, so set it before pairing.
    listener
        .sidecar
        .set_pair_peer_wait(Duration::from_millis(300));
    let (mut lc, _dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;

    // The listener confirms; the dialer's human never answers. The wait for the
    // peer's decision must end on its own with the existing expiry code.
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    let resp = tokio::time::timeout(Duration::from_secs(10), lc.response("c"))
        .await
        .expect("a silent peer must not hang pair.confirm");
    assert_eq!(resp["error"]["code"], "pairing_expired");
    assert!(listener.trust.lock().await.list().is_empty());
}

#[tokio::test]
async fn expired_ticket_is_refused() {
    let dialer = build_node(Role::Dial).await;
    let mut dc = Client::connect(&dialer.sidecar, dialer.dir.path()).await;

    // A ticket whose window closed in the past is refused without a dial.
    let stale = Ticket {
        node_id: "0".repeat(64),
        relay_url: None,
        direct_addresses: vec![],
        nonce: "00".repeat(16),
        expires_at: 1,
    };
    dc.send(json!({"id":"a","method":"pair.accept","params":{"ticket":stale.encode()}}))
        .await;
    let resp = dc.response("a").await;
    assert_eq!(resp["error"]["code"], "pairing_expired");
}

#[tokio::test]
async fn offer_is_single_use() {
    let listener = build_node(Role::Listen).await;
    let first = build_node(Role::Dial).await;
    let second = build_node(Role::Dial).await;
    tokio::spawn(Arc::clone(&listener.sidecar).run_listener());

    let mut lc = Client::connect(&listener.sidecar, listener.dir.path()).await;
    lc.send(json!({"id":"offer","method":"pair.offer","params":{"label":"phone"}}))
        .await;
    let ticket = lc.response("offer").await["result"]["ticket"].clone();

    // The first dialer consumes the offer's single inbound slot.
    let mut fc = Client::connect(&first.sidecar, first.dir.path()).await;
    fc.send(json!({"id":"a","method":"pair.accept","params":{"ticket":ticket}}))
        .await;
    assert_eq!(fc.response("a").await["ok"], true);

    // A second dialer replaying the same ticket is rejected: the offer is consumed.
    let mut sc = Client::connect(&second.sidecar, second.dir.path()).await;
    sc.send(json!({"id":"b","method":"pair.accept","params":{"ticket":ticket}}))
        .await;
    let resp = sc.response("b").await;
    assert_eq!(resp["error"]["code"], "pairing_expired");
}

#[tokio::test]
async fn abandoned_offer_expires_and_frees_the_slot() {
    let listener = build_node(Role::Listen).await;
    let mut lc = Client::connect(&listener.sidecar, listener.dir.path()).await;

    // A zero-length window: with no dialer, the offer must close on expiry
    // (transport spec 4.4) rather than wedge the slot forever.
    lc.send(json!({"id":"first","method":"pair.offer","params":{"label":"x","window_s":0}}))
        .await;
    assert_eq!(lc.response("first").await["ok"], true);

    // Once expiry fires, a fresh offer succeeds instead of `already_pairing`.
    let mut freed = false;
    for i in 0..50 {
        let id = format!("retry{i}");
        lc.send(json!({"id":id,"method":"pair.offer","params":{"window_s":0}}))
            .await;
        let resp = lc.response(&id).await;
        if resp["ok"] == true {
            freed = true;
            break;
        }
        assert_eq!(resp["error"]["code"], "already_pairing");
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(freed, "an expired offer must free the slot for a new offer");
}

#[tokio::test]
async fn wrong_nonce_connection_does_not_burn_the_offer() {
    // A NodeId holder who reaches the open pairing window with a wrong nonce must
    // not be able to consume the one-shot offer and grief the legitimate dialer
    // (transport spec 4.4). The offer is re-armed after the forged connection is
    // rejected, so the real dialer still pairs.
    let listener = build_node(Role::Listen).await;
    let attacker = build_node(Role::Dial).await;
    let legit = build_node(Role::Dial).await;
    tokio::spawn(Arc::clone(&listener.sidecar).run_listener());

    let mut lc = Client::connect(&listener.sidecar, listener.dir.path()).await;
    lc.send(json!({"id":"offer","method":"pair.offer","params":{"label":"phone"}}))
        .await;
    let real_ticket = lc.response("offer").await["result"]["ticket"]
        .as_str()
        .unwrap()
        .to_string();

    // Forge a ticket that keeps the real address hints but carries a wrong nonce.
    let real = Ticket::decode(&real_ticket).unwrap();
    let forged = Ticket {
        nonce: "11".repeat(16),
        ..real.clone()
    };

    // The forged connection is rejected as an expired/absent offer...
    let mut ac = Client::connect(&attacker.sidecar, attacker.dir.path()).await;
    ac.send(json!({"id":"a","method":"pair.accept","params":{"ticket":forged.encode()}}))
        .await;
    assert_eq!(ac.response("a").await["error"]["code"], "pairing_expired");

    // ...and the legitimate dialer can still complete pairing: the offer survived.
    // A transient Dialing placeholder during the re-arm yields pairing_expired, so
    // retry within the window until the offer is re-armed.
    let mut dc = Client::connect(&legit.sidecar, legit.dir.path()).await;
    let mut paired = false;
    for i in 0..50 {
        let id = format!("g{i}");
        dc.send(json!({
            "id":id,"method":"pair.accept",
            "params":{"ticket":real_ticket,"label":"Mac mini"}
        }))
        .await;
        let resp = dc.response(&id).await;
        if resp["ok"] == true {
            paired = true;
            break;
        }
        assert_eq!(
            resp["error"]["code"], "pairing_expired",
            "unexpected error while the offer should still be open: {resp}"
        );
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(
        paired,
        "a wrong-nonce connection must not burn the one-shot pairing offer"
    );
}

#[tokio::test]
async fn revoke_tears_down_live_tunnel_and_blocks_redial() {
    // A real backend so the first tunnel is genuinely live end to end.
    let backend = start_health_service().await;
    let listener = build_node_with_backend(Role::Listen, backend).await;
    let dialer = build_node(Role::Dial).await;

    // Pair them so the dialer is on the listener's allowlist.
    let (mut lc, mut dc, _ticket, _digits) = drive_to_sas(&listener, &dialer).await;
    lc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    dc.send(json!({"id":"c","method":"pair.confirm","params":{"match":true}}))
        .await;
    lc.response("c").await;
    dc.response("c").await;
    let dialer_id = dialer.sidecar.node_id();
    let listener_id = listener.sidecar.node_id();
    let hint = listener.sidecar.node_info().node_addr;

    // Open a live data tunnel from a fresh control connection.
    let mut tc = Client::connect(&dialer.sidecar, dialer.dir.path()).await;
    tc.send(json!({
        "id":"t","method":"tunnel.open",
        "params":{"node_id":listener_id,"node_addr":{
            "node_id":listener_id,"direct_addresses":hint.direct_addresses}}
    }))
    .await;
    assert_eq!(tc.response("t").await["ok"], true);
    // The socket is now raw passthrough; prove the tunnel carries bytes.
    tc.writer.write_all(b"GET /health\r\n\r\n").await.unwrap();
    let mut reply = String::new();
    tc.reader.read_line(&mut reply).await.unwrap();
    assert!(
        reply.contains("ok"),
        "tunnel should reach the backend: {reply}"
    );

    // Revoke on the listener: it tears down the live connection.
    lc.send(json!({"id":"r","method":"trust.revoke","params":{"node_id":dialer_id}}))
        .await;
    let revoke = lc.response("r").await;
    assert_eq!(revoke["ok"], true, "revoke failed: {revoke}");
    assert!(
        revoke["result"]["torn_down"].as_u64().unwrap() >= 1,
        "a live connection must be torn down: {revoke}"
    );

    // The revoked peer's next dial is refused with peer_revoked, distinct from an
    // unknown peer's peer_not_allowed.
    let mut rc = Client::connect(&dialer.sidecar, dialer.dir.path()).await;
    rc.send(json!({
        "id":"t2","method":"tunnel.open",
        "params":{"node_id":listener_id,"node_addr":{
            "node_id":listener_id,"direct_addresses":hint.direct_addresses}}
    }))
    .await;
    let resp = rc.response("t2").await;
    assert_eq!(resp["error"]["code"], "peer_revoked", "got: {resp}");
}

/// Build a listener whose accepted tunnels bridge to `backend`.
async fn build_node_with_backend(role: Role, backend: SocketAddr) -> Node {
    let dir = tempfile::tempdir().unwrap();
    let key = load_or_create_secret_key(&dir.path().join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&dir.path().join("trust.json")).unwrap(),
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
    Node {
        sidecar,
        trust,
        dir,
    }
}

/// A loopback service that replies to any request with a one-line health body.
async fn start_health_service() -> SocketAddr {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            tokio::spawn(async move {
                use tokio::io::AsyncReadExt;
                let mut buf = [0u8; 256];
                let _ = sock.read(&mut buf).await;
                let _ = sock.write_all(b"{\"status\":\"ok\"}\n").await;
            });
        }
    });
    addr
}
