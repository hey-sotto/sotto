// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

//! A long-lived dialer endpoint must reach a listener that restarted on the same key.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use sotto_sidecar::config::Config;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::sync::Mutex;

async fn build(
    role: Role,
    dir: &std::path::Path,
    bind: SocketAddr,
) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let config = Config::parse("[relay]\nmode = \"disabled\"\n").unwrap();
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

#[tokio::test]
async fn dialer_reaches_a_listener_that_restarted_on_the_same_key() {
    let ldir = tempfile::tempdir().unwrap();
    let ddir = tempfile::tempdir().unwrap();
    let port = {
        let s = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        s.local_addr().unwrap().port()
    };
    let bind: SocketAddr = format!("127.0.0.1:{port}").parse().unwrap();
    let (dialer, dtrust) = build(Role::Dial, ddir.path(), "127.0.0.1:0".parse().unwrap()).await;

    let (listener, ltrust) = build(Role::Listen, ldir.path(), bind).await;
    ltrust
        .lock()
        .await
        .add(&dialer.node_id(), "p", "dialer", "t")
        .unwrap();
    dtrust
        .lock()
        .await
        .add(&listener.node_id(), "m", "listener", "t")
        .unwrap();
    let id = listener.node_id();
    let hint = listener.node_info().node_addr;
    let rx = listener.take_control_streams().unwrap();
    let task = tokio::spawn(Arc::clone(&listener).run_listener());
    let first = dialer
        .open_control_stream(&id, Some(hint.clone()))
        .await
        .expect("first dial");

    // Restart the listener on the same key and port (abrupt: no graceful close).
    listener.shutdown().await;
    task.abort();
    drop(rx);
    drop(listener);
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (listener2, _ltrust2) = build(Role::Listen, ldir.path(), bind).await;
    assert_eq!(listener2.node_id(), id);
    let _rx2 = listener2.take_control_streams().unwrap();
    tokio::spawn(Arc::clone(&listener2).run_listener());

    for attempt in 0..3 {
        let r = tokio::time::timeout(
            Duration::from_secs(15),
            dialer.open_control_stream(&id, Some(hint.clone())),
        )
        .await;
        match r {
            Ok(Ok(_)) => {
                drop(first);
                return;
            }
            other => eprintln!("attempt {attempt}: {:?}", other.map(|x| x.err())),
        }
    }
    panic!("dialer never reached the restarted listener");
}
