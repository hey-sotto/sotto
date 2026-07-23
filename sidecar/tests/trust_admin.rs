// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Trust-administration control RPC tests (transport.md sections 2.6, 5.5).
//!
//! The mac-app's Devices pane is built entirely on these three methods over the
//! local NDJSON socket: `trust.list` to read the paired peers, `trust.rename` to
//! relabel one, and `trust.revoke` to unpair it. They are exercised here through a
//! real socket rather than against `TrustStore` directly, because the wire shape
//! (field names, error codes) is the contract the Swift client decodes.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::Mutex;

/// A relay-disabled, direct-only configuration for offline testing.
fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

/// Build a listener sidecar with a fresh state dir, plus its shared trust store.
async fn build_listener(state_dir: &std::path::Path) -> (Arc<Sidecar>, Arc<Mutex<TrustStore>>) {
    let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
    let backend: SocketAddr = "127.0.0.1:9".parse().unwrap();
    let key = load_or_create_secret_key(&state_dir.join("node.key")).unwrap();
    let trust = Arc::new(Mutex::new(
        TrustStore::load(&state_dir.join("trust.json")).unwrap(),
    ));
    let sidecar = Sidecar::build(
        Role::Listen,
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
async fn connect_retry(path: &std::path::Path) -> UnixStream {
    for _ in 0..50 {
        if let Ok(stream) = UnixStream::connect(path).await {
            return stream;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("control socket never became connectable");
}

/// A connected control client that sends one request and reads one response line.
struct Client {
    reader: BufReader<UnixStream>,
}

impl Client {
    async fn open(path: &std::path::Path) -> Self {
        Self {
            reader: BufReader::new(connect_retry(path).await),
        }
    }

    async fn call(&mut self, id: &str, method: &str, params: Value) -> Value {
        let mut line = json!({"id": id, "method": method, "params": params}).to_string();
        line.push('\n');
        self.reader
            .get_mut()
            .write_all(line.as_bytes())
            .await
            .unwrap();
        let mut answer = String::new();
        tokio::time::timeout(Duration::from_secs(5), self.reader.read_line(&mut answer))
            .await
            .expect("control reply should not hang")
            .unwrap();
        serde_json::from_str(answer.trim_end()).unwrap()
    }
}

#[tokio::test]
async fn trust_list_carries_the_fields_the_devices_pane_shows() {
    let dir = tempfile::tempdir().unwrap();
    let (sidecar, trust) = build_listener(dir.path()).await;
    trust
        .lock()
        .await
        .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
        .unwrap();

    let socket = dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket.clone(), Arc::clone(&sidecar)));
    let mut client = Client::open(&socket).await;

    let resp = client.call("1", "trust.list", json!({})).await;
    assert_eq!(resp["ok"], true, "trust.list failed: {resp}");
    let peers = resp["result"]["peers"].as_array().unwrap();
    assert_eq!(peers.len(), 1);
    assert_eq!(peers[0]["node_id"], "a91c7f");
    assert_eq!(peers[0]["label"], "Pixel 8");
    assert_eq!(peers[0]["role"], "dialer");
    assert_eq!(peers[0]["added_via"], "pair-sas-v1");
    assert!(peers[0]["added_at"].is_i64());
    assert_eq!(peers[0]["revoked"], false);
    // Never connected yet, so the pane has nothing to show for last-seen.
    assert!(peers[0]["last_seen"].is_null());
}

#[tokio::test]
async fn trust_rename_relabels_the_peer_and_the_listing_follows() {
    let dir = tempfile::tempdir().unwrap();
    let (sidecar, trust) = build_listener(dir.path()).await;
    trust
        .lock()
        .await
        .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
        .unwrap();

    let socket = dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket.clone(), Arc::clone(&sidecar)));
    let mut client = Client::open(&socket).await;

    let resp = client
        .call(
            "1",
            "trust.rename",
            json!({"node_id": "a91c7f", "label": "  Work phone  "}),
        )
        .await;
    assert_eq!(resp["ok"], true, "trust.rename failed: {resp}");
    assert_eq!(resp["result"]["node_id"], "a91c7f");
    // The label is stored trimmed, so a stray space cannot make two devices look
    // like the same one in the list.
    assert_eq!(resp["result"]["label"], "Work phone");

    let resp = client.call("2", "trust.list", json!({})).await;
    assert_eq!(resp["result"]["peers"][0]["label"], "Work phone");
}

#[tokio::test]
async fn trust_rename_rejects_an_unknown_peer_and_an_empty_label() {
    let dir = tempfile::tempdir().unwrap();
    let (sidecar, trust) = build_listener(dir.path()).await;
    trust
        .lock()
        .await
        .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
        .unwrap();

    let socket = dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket.clone(), Arc::clone(&sidecar)));
    let mut client = Client::open(&socket).await;

    let resp = client
        .call(
            "1",
            "trust.rename",
            json!({"node_id": "deadbeef", "label": "Ghost"}),
        )
        .await;
    assert_eq!(resp["ok"], false);
    assert_eq!(resp["error"]["code"], "not_paired");

    let resp = client
        .call(
            "2",
            "trust.rename",
            json!({"node_id": "a91c7f", "label": "   "}),
        )
        .await;
    assert_eq!(resp["ok"], false);
    assert_eq!(resp["error"]["code"], "bad_params");

    let resp = client
        .call(
            "3",
            "trust.rename",
            json!({"node_id": "a91c7f", "label": "x".repeat(200)}),
        )
        .await;
    assert_eq!(resp["ok"], false, "an unbounded label must be refused");
    assert_eq!(resp["error"]["code"], "bad_params");

    // None of the rejections touched the stored label.
    let resp = client.call("4", "trust.list", json!({})).await;
    assert_eq!(resp["result"]["peers"][0]["label"], "Pixel 8");
}

#[tokio::test]
async fn trust_revoke_drops_the_peer_from_the_listing() {
    let dir = tempfile::tempdir().unwrap();
    let (sidecar, trust) = build_listener(dir.path()).await;
    trust
        .lock()
        .await
        .add("a91c7f", "Pixel 8", "dialer", "pair-sas-v1")
        .unwrap();

    let socket = dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket.clone(), Arc::clone(&sidecar)));
    let mut client = Client::open(&socket).await;

    let resp = client
        .call("1", "trust.revoke", json!({"node_id": "a91c7f"}))
        .await;
    assert_eq!(resp["ok"], true, "trust.revoke failed: {resp}");
    assert_eq!(resp["result"]["revoked_node_id"], "a91c7f");
    assert_eq!(resp["result"]["torn_down"], 0);

    let resp = client.call("2", "trust.list", json!({})).await;
    assert!(resp["result"]["peers"].as_array().unwrap().is_empty());

    // A revoked peer keeps its audit entry but can no longer be relabelled.
    let resp = client
        .call(
            "3",
            "trust.rename",
            json!({"node_id": "a91c7f", "label": "Old phone"}),
        )
        .await;
    assert_eq!(resp["ok"], false);
    assert_eq!(resp["error"]["code"], "not_paired");
}
