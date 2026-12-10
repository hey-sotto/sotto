// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

//! The dial sidecar rebuilds its iroh endpoint after a run of failed dials
//! (issue #68: a phone stuck on "Reconnecting" until force-stopped).

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use sotto_sidecar::config::Config;
use sotto_sidecar::identity::{load_or_create_secret_key, node_id_hex};
use sotto_sidecar::node::{RedialPolicy, Role, Sidecar};
use sotto_sidecar::protocol::NodeAddrWire;
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::sync::Mutex;

const THRESHOLD: u32 = 3;

async fn build(
    role: Role,
    dir: &std::path::Path,
    bind: SocketAddr,
    dial_timeout_ms: u64,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let config = Config::parse(&format!(
        "[relay]\nmode = \"disabled\"\n[connect]\ndial_timeout_ms = {dial_timeout_ms}\n"
    ))
    .unwrap();
    let key = load_or_create_secret_key(&dir.join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&dir.join("trust.json")).unwrap(),
    ));
    let sc = Sidecar::build(
        role,
        key,
        config,
        Arc::clone(&trust),
        "127.0.0.1:9".parse().unwrap(),
        Some(bind),
        DATA_ALPN.to_vec(),
        Vec::new(),
    )
    .await
    .unwrap();
    (sc, trust)
}

/// A peer id nobody listens for, with a dead loopback hint.
fn dead_peer() -> (String, NodeAddrWire) {
    let id = node_id_hex(&iroh::SecretKey::generate().public());
    let hint = NodeAddrWire {
        node_id: id.clone(),
        relay_url: None,
        direct_addresses: vec!["127.0.0.1:9".to_string()],
    };
    (id, hint)
}

struct Fixture {
    _dirs: Vec<tempfile::TempDir>,
    dialer: Arc<Sidecar>,
    listener: Arc<Sidecar>,
    live_id: String,
    live_hint: NodeAddrWire,
    dead_id: String,
    dead_hint: NodeAddrWire,
}

/// The dialer's deadline: long enough for a real loopback handshake on a loaded
/// CI host. Dead-peer dials wait out all of it, so keep it modest.
const DIALER_TIMEOUT_MS: u64 = 1500;

async fn fixture(policy: RedialPolicy) -> Fixture {
    fixture_on(policy, "127.0.0.1:0".parse().unwrap()).await
}

async fn fixture_on(policy: RedialPolicy, dialer_bind: SocketAddr) -> Fixture {
    let ldir = tempfile::tempdir().unwrap();
    let ddir = tempfile::tempdir().unwrap();
    let loopback: SocketAddr = "127.0.0.1:0".parse().unwrap();
    let (dialer, dtrust) = build(Role::Dial, ddir.path(), dialer_bind, DIALER_TIMEOUT_MS).await;
    let (listener, ltrust) = build(Role::Listen, ldir.path(), loopback, 400).await;
    ltrust
        .lock()
        .await
        .add(&dialer.node_id(), "p", "dialer", "t")
        .unwrap();
    let (dead_id, dead_hint) = dead_peer();
    {
        let mut trust = dtrust.lock().await;
        trust
            .add(&listener.node_id(), "m", "listener", "t")
            .unwrap();
        trust.add(&dead_id, "gone", "listener", "t").unwrap();
    }
    let live_id = listener.node_id();
    let live_hint = listener.node_info().node_addr;
    let _rx = listener.take_control_streams().unwrap();
    tokio::spawn(Arc::clone(&listener).run_listener());
    let f = Fixture {
        _dirs: vec![ldir, ddir],
        dialer,
        listener,
        live_id,
        live_hint,
        dead_id,
        dead_hint,
    };
    // Warm up under the default policy (a rebuild needs 4 failures, the retries
    // below allow 2), so the first timed dial is not a cold handshake.
    dial_live(&f).await;
    f.dialer.set_redial_policy(policy);
    f
}

fn policy(min_interval: Duration) -> RedialPolicy {
    RedialPolicy {
        threshold: THRESHOLD,
        min_interval,
    }
}

async fn dial_dead(f: &Fixture) {
    let r = f
        .dialer
        .open_control_stream(&f.dead_id, Some(f.dead_hint.clone()))
        .await;
    assert!(r.is_err(), "a dead peer must not connect");
}

/// A live dial, retried like `redial_after_restart.rs` so a slow handshake on a
/// loaded host does not fail the test. The caller's failure count must leave room
/// for one failed attempt (the policy thresholds here are 3 with at most 2 prior).
async fn dial_live(f: &Fixture) {
    let mut last = None;
    for _ in 0..3 {
        match f
            .dialer
            .open_control_stream(&f.live_id, Some(f.live_hint.clone()))
            .await
        {
            Ok(_) => return,
            Err(e) => last = Some(e),
        }
    }
    panic!("live dial failed: {last:?}");
}

#[tokio::test]
async fn consecutive_failed_dials_rebuild_the_endpoint() {
    let f = fixture(policy(Duration::ZERO)).await;
    let node_id = f.dialer.node_id();
    assert_eq!(f.dialer.endpoint_generation(), 0);
    for _ in 0..THRESHOLD - 1 {
        dial_dead(&f).await;
    }
    assert_eq!(f.dialer.endpoint_generation(), 0, "below the threshold");
    dial_dead(&f).await;
    assert_eq!(
        f.dialer.endpoint_generation(),
        1,
        "rebuilt at the threshold"
    );
    assert_eq!(f.dialer.node_id(), node_id, "the identity is unchanged");
}

#[tokio::test]
async fn a_successful_dial_resets_the_failure_count() {
    let f = fixture(policy(Duration::ZERO)).await;
    for _ in 0..THRESHOLD - 1 {
        dial_dead(&f).await;
    }
    dial_live(&f).await;
    for _ in 0..THRESHOLD - 1 {
        dial_dead(&f).await;
    }
    assert_eq!(f.dialer.endpoint_generation(), 0);
}

#[tokio::test]
async fn a_dial_after_a_rebuild_reaches_a_live_listener() {
    let f = fixture(policy(Duration::ZERO)).await;
    for _ in 0..THRESHOLD {
        dial_dead(&f).await;
    }
    assert_eq!(f.dialer.endpoint_generation(), 1);
    dial_live(&f).await;
    assert_eq!(
        f.dialer.endpoint_generation(),
        1,
        "success does not rebuild"
    );
    f.listener.shutdown().await;
}

#[tokio::test]
async fn rebuilds_are_rate_limited_for_an_offline_peer() {
    let f = fixture(policy(Duration::from_secs(3600))).await;
    for _ in 0..THRESHOLD * 2 {
        dial_dead(&f).await;
    }
    assert_eq!(
        f.dialer.endpoint_generation(),
        1,
        "one rebuild per interval"
    );
}

#[tokio::test]
async fn a_listener_never_rebuilds_its_endpoint() {
    let f = fixture(policy(Duration::ZERO)).await;
    f.listener.set_redial_policy(policy(Duration::ZERO));
    let (id, hint) = dead_peer();
    f.listener
        .trust_store()
        .lock()
        .await
        .add(&id, "gone", "dialer", "t")
        .unwrap();
    for _ in 0..THRESHOLD * 2 {
        let _ = f
            .listener
            .open_control_stream(&id, Some(hint.clone()))
            .await;
    }
    assert_eq!(f.listener.endpoint_generation(), 0);
}

/// `SOTTO_IROH_BIND_PORT` pins a non-zero port. The fresh endpoint cannot bind it
/// while the old one still holds it, so the rebuild falls back to an ephemeral port.
#[tokio::test]
async fn a_fixed_bind_port_still_rebuilds() {
    let probe = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);
    let f = fixture_on(
        policy(Duration::ZERO),
        format!("127.0.0.1:{port}").parse().unwrap(),
    )
    .await;
    for _ in 0..THRESHOLD {
        dial_dead(&f).await;
    }
    assert_eq!(
        f.dialer.endpoint_generation(),
        1,
        "rebuilt although the port was taken"
    );
    let bound = f.dialer.endpoint_bound_sockets();
    assert!(
        !bound.is_empty() && bound.iter().all(|a| a.port() != port),
        "the rebuild must fall back off the pinned port, got {bound:?}"
    );
    dial_live(&f).await;
}
