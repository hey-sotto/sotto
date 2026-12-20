// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

//! Chunked upload integration tests for the `sotto/data/1` bridge.
//!
//! The phone streams an `audio/ogg` body as `Transfer-Encoding: chunked` in about
//! 100 ms pages while it reads the response (audio spec section 12). These tests
//! drive that shape through a dialer sidecar and a listener sidecar to a local
//! HTTP-ish backend and prove the bridge passes the body incrementally, passes an
//! early response back before the request body ends, frees the tunnel on a
//! mid-upload cancel, and survives a long idle gap. The relay is disabled so the
//! tests run offline.
//!
//! The "ten second" and "thirty second" cases scale only the page count (pacing
//! is 20 ms and 5 ms), not elapsed link time. The real-time cases are the 3 s
//! upload, the 5 s gap and the 17 s gap, which run on the wall clock.

use std::net::SocketAddr;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;
use sotto_sidecar::DATA_ALPN;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, UnixStream};
use tokio::sync::Mutex;

/// What the backend has seen, shared with the test body.
#[derive(Default)]
struct Seen {
    /// Request body bytes received so far (raw chunked framing included).
    body_bytes: AtomicUsize,
    /// The request head arrived.
    head: AtomicBool,
    /// The chunked terminator arrived.
    body_done: AtomicBool,
    /// The client side ended (EOF or error) before the terminator.
    aborted: AtomicBool,
}

/// How the backend answers.
#[derive(Clone, Copy)]
enum Reply {
    /// Reply once, after the whole body: `received=<n>`.
    AfterBody,
    /// Send response headers and a first line as soon as the head arrives, then
    /// the final line after the body.
    Early,
}

/// A raw HTTP backend that reads a chunked request incrementally.
async fn start_backend(reply: Reply) -> (SocketAddr, Arc<Seen>) {
    let seen = Arc::new(Seen::default());
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let shared = Arc::clone(&seen);
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            let seen = Arc::clone(&shared);
            tokio::spawn(async move {
                let mut buf = Vec::new();
                let mut chunk = vec![0u8; 8192];
                let mut head_len = None;
                let mut tail = Vec::new();
                loop {
                    let n = match sock.read(&mut chunk).await {
                        Ok(0) | Err(_) => {
                            if !seen.body_done.load(Ordering::SeqCst) {
                                seen.aborted.store(true, Ordering::SeqCst);
                            }
                            return;
                        }
                        Ok(n) => n,
                    };
                    let data = &chunk[..n];
                    match head_len {
                        None => {
                            buf.extend_from_slice(data);
                            if let Some(i) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                                head_len = Some(i + 4);
                                seen.head.store(true, Ordering::SeqCst);
                                let rest = buf[i + 4..].to_vec();
                                seen.body_bytes.fetch_add(rest.len(), Ordering::SeqCst);
                                tail = rest;
                                if matches!(reply, Reply::Early) {
                                    let early = b"HTTP/1.1 200 OK\r\n\
                                        Transfer-Encoding: chunked\r\n\
                                        Content-Type: text/plain\r\n\r\n\
                                        8\r\npartial\n\r\n";
                                    if sock.write_all(early).await.is_err() {
                                        return;
                                    }
                                }
                            }
                        }
                        Some(_) => {
                            seen.body_bytes.fetch_add(n, Ordering::SeqCst);
                            tail.extend_from_slice(data);
                        }
                    }
                    if tail.ends_with(b"0\r\n\r\n") {
                        seen.body_done.store(true, Ordering::SeqCst);
                        let text = format!("received={}\n", seen.body_bytes.load(Ordering::SeqCst));
                        let out = match reply {
                            Reply::AfterBody => format!(
                                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\
                                 Connection: close\r\n\r\n{text}",
                                text.len()
                            ),
                            Reply::Early => {
                                format!("{:x}\r\n{text}\r\n0\r\n\r\n", text.len())
                            }
                        };
                        let _ = sock.write_all(out.as_bytes()).await;
                        let _ = sock.shutdown().await;
                        return;
                    }
                    if tail.len() > 16 {
                        tail.drain(..tail.len() - 16);
                    }
                }
            });
        }
    });
    (addr, seen)
}

fn offline_config() -> Config {
    Config::parse("[relay]\nmode = \"disabled\"\n").unwrap()
}

async fn build_sidecar(
    role: Role,
    state_dir: &std::path::Path,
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

async fn connect_retry(path: &std::path::Path) -> UnixStream {
    for _ in 0..50 {
        if let Ok(stream) = UnixStream::connect(path).await {
            return stream;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("control socket never became connectable");
}

/// A paired listener and dialer plus the dialer's control socket path.
struct Topology {
    listener: Arc<Sidecar>,
    dialer: Arc<Sidecar>,
    socket: std::path::PathBuf,
    _dirs: (tempfile::TempDir, tempfile::TempDir),
}

async fn topology(backend: SocketAddr) -> Topology {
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
    tokio::spawn(Arc::clone(&listener).run_listener());
    let socket = dialer_dir.path().join("sidecar.sock");
    tokio::spawn(control::serve(socket.clone(), Arc::clone(&dialer)));
    Topology {
        listener,
        dialer,
        socket,
        _dirs: (listener_dir, dialer_dir),
    }
}

/// Open a tunnel to the listener and return the raw passthrough socket.
async fn open_tunnel(topo: &Topology) -> UnixStream {
    let addr = topo.listener.node_info().node_addr;
    let id = topo.listener.node_id();
    let open = serde_json::json!({
        "id": "t",
        "method": "tunnel.open",
        "params": {
            "node_id": id,
            "node_addr": {"node_id": id, "direct_addresses": addr.direct_addresses},
        }
    });
    let mut reader = BufReader::new(connect_retry(&topo.socket).await);
    let mut line = open.to_string();
    line.push('\n');
    reader.get_mut().write_all(line.as_bytes()).await.unwrap();
    let mut resp = String::new();
    reader.read_line(&mut resp).await.unwrap();
    let v: serde_json::Value = serde_json::from_str(resp.trim_end()).unwrap();
    assert_eq!(v["ok"], true, "tunnel.open failed: {resp}");
    // No bytes follow the reply line until we write, so the buffer is empty.
    assert!(reader.buffer().is_empty());
    reader.into_inner()
}

const HEAD: &[u8] = b"POST /v1/transcribe HTTP/1.1\r\nHost: mac\r\n\
    Content-Type: audio/ogg\r\nTransfer-Encoding: chunked\r\n\r\n";

fn frame(payload: &[u8]) -> Vec<u8> {
    let mut out = format!("{:x}\r\n", payload.len()).into_bytes();
    out.extend_from_slice(payload);
    out.extend_from_slice(b"\r\n");
    out
}

/// Poll until `cond` holds or `limit` passes.
async fn wait_for(limit: Duration, mut cond: impl FnMut() -> bool) -> bool {
    let end = Instant::now() + limit;
    while Instant::now() < end {
        if cond() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    cond()
}

async fn read_to_end_timeout(sock: &mut UnixStream, limit: Duration) -> String {
    let mut out = Vec::new();
    tokio::time::timeout(limit, sock.read_to_end(&mut out))
        .await
        .expect("response timed out")
        .unwrap();
    String::from_utf8_lossy(&out).into_owned()
}

/// Stream `chunks` pages of `page` bytes every `pace`, asserting after each
/// write that the backend has the bytes before the body is closed.
async fn run_stream(chunks: usize, page: usize, pace: Duration) {
    let (backend, seen) = start_backend(Reply::AfterBody).await;
    let topo = topology(backend).await;
    let mut sock = open_tunnel(&topo).await;

    sock.write_all(HEAD).await.unwrap();
    let payload = vec![b'a'; page];
    let mut sent = 0usize;
    for i in 0..chunks {
        let framed = frame(&payload);
        sock.write_all(&framed).await.unwrap();
        sent += framed.len();
        // The backend must see this page while the body is still open.
        let ok = wait_for(Duration::from_secs(5), || {
            seen.body_bytes.load(Ordering::SeqCst) >= sent
        })
        .await;
        assert!(ok, "page {i} was buffered by the bridge");
        assert!(
            !seen.body_done.load(Ordering::SeqCst),
            "body must still be open"
        );
        tokio::time::sleep(pace).await;
    }
    sock.write_all(b"0\r\n\r\n").await.unwrap();
    let text = read_to_end_timeout(&mut sock, Duration::from_secs(10)).await;
    assert!(text.starts_with("HTTP/1.1 200 OK"), "got: {text}");
    assert!(seen.body_done.load(Ordering::SeqCst));
    assert!(
        text.contains(&format!("received={}", sent + 5)),
        "server count mismatch: {text}"
    );
}

#[tokio::test]
async fn one_second_upload_streams_incrementally() {
    run_stream(10, 1500, Duration::from_millis(100)).await;
}

#[tokio::test]
async fn three_second_real_time_upload_streams_incrementally() {
    run_stream(30, 1500, Duration::from_millis(100)).await;
}

#[tokio::test]
async fn ten_second_page_count_streams_incrementally() {
    // 100 pages at 20 ms: the same page count as 10 s of audio, time scaled down.
    run_stream(100, 1500, Duration::from_millis(20)).await;
}

#[tokio::test]
async fn thirty_second_page_count_streams_incrementally() {
    // 300 pages at 5 ms: the page count of a 30 s utterance, time scaled down.
    run_stream(300, 1500, Duration::from_millis(5)).await;
}

#[tokio::test]
async fn early_response_reaches_client_before_body_ends() {
    let (backend, seen) = start_backend(Reply::Early).await;
    let topo = topology(backend).await;
    let mut sock = open_tunnel(&topo).await;

    sock.write_all(HEAD).await.unwrap();
    sock.write_all(&frame(&[b'a'; 1500])).await.unwrap();

    // The early headers and first line must arrive while the body is open.
    let mut got = Vec::new();
    let mut chunk = [0u8; 1024];
    let early = tokio::time::timeout(Duration::from_secs(5), async {
        while !String::from_utf8_lossy(&got).contains("partial") {
            let n = sock.read(&mut chunk).await.unwrap();
            assert!(n > 0, "response closed before the early line");
            got.extend_from_slice(&chunk[..n]);
        }
    })
    .await;
    assert!(early.is_ok(), "early response never reached the client");
    assert!(!seen.body_done.load(Ordering::SeqCst));
    assert!(String::from_utf8_lossy(&got).starts_with("HTTP/1.1 200 OK"));

    // Keep writing after reading the response head, then close the body.
    sock.write_all(&frame(&[b'b'; 1500])).await.unwrap();
    sock.write_all(b"0\r\n\r\n").await.unwrap();
    let rest = read_to_end_timeout(&mut sock, Duration::from_secs(10)).await;
    assert!(rest.contains("received="), "final line missing: {rest}");
}

#[tokio::test]
async fn mid_upload_cancel_frees_the_tunnel() {
    let (backend, seen) = start_backend(Reply::AfterBody).await;
    let topo = topology(backend).await;
    let mut sock = open_tunnel(&topo).await;

    sock.write_all(HEAD).await.unwrap();
    sock.write_all(&frame(&[b'a'; 1500])).await.unwrap();
    assert!(
        wait_for(Duration::from_secs(5), || seen
            .body_bytes
            .load(Ordering::SeqCst)
            > 1000)
        .await
    );
    assert_eq!(topo.listener.status().await.active_tunnels, 1);

    // The client goes away mid-body.
    drop(sock);

    assert!(
        wait_for(Duration::from_secs(5), || seen
            .aborted
            .load(Ordering::SeqCst))
        .await,
        "backend never saw the client end"
    );
    let end = Instant::now() + Duration::from_secs(10);
    loop {
        let l = topo.listener.status().await.active_tunnels;
        let d = topo.dialer.status().await.active_tunnels;
        if l == 0 && d == 0 {
            break;
        }
        assert!(
            Instant::now() < end,
            "tunnel not freed: listener={l} dialer={d}"
        );
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

#[tokio::test]
async fn five_second_pause_between_chunks_does_not_kill_the_stream() {
    let (backend, seen) = start_backend(Reply::AfterBody).await;
    let topo = topology(backend).await;
    let mut sock = open_tunnel(&topo).await;

    sock.write_all(HEAD).await.unwrap();
    sock.write_all(&frame(&[b'a'; 1500])).await.unwrap();
    tokio::time::sleep(Duration::from_secs(5)).await;
    sock.write_all(&frame(&[b'b'; 1500])).await.unwrap();
    assert!(
        wait_for(Duration::from_secs(5), || {
            seen.body_bytes.load(Ordering::SeqCst) >= 2 * 1500
        })
        .await,
        "chunk after the pause never arrived"
    );
    sock.write_all(b"0\r\n\r\n").await.unwrap();
    let text = read_to_end_timeout(&mut sock, Duration::from_secs(10)).await;
    assert!(text.contains("received="), "got: {text}");
}

/// A speech pause plus Opus DTX silence can leave an upload with no bytes for
/// longer than the 15 s path idle bound iroh sets by default. The 5 s iroh
/// keepalive must hold the connection open across that gap.
#[tokio::test]
async fn seventeen_second_pause_mid_body_does_not_kill_the_stream() {
    let (backend, seen) = start_backend(Reply::AfterBody).await;
    let topo = topology(backend).await;
    let mut sock = open_tunnel(&topo).await;

    sock.write_all(HEAD).await.unwrap();
    sock.write_all(&frame(&[b'a'; 1500])).await.unwrap();
    tokio::time::sleep(Duration::from_secs(17)).await;
    sock.write_all(&frame(&[b'b'; 1500])).await.unwrap();
    assert!(
        wait_for(Duration::from_secs(5), || {
            seen.body_bytes.load(Ordering::SeqCst) >= 2 * 1500
        })
        .await,
        "chunk after the 17 s pause never arrived"
    );
    sock.write_all(b"0\r\n\r\n").await.unwrap();
    let text = read_to_end_timeout(&mut sock, Duration::from_secs(10)).await;
    assert!(text.contains("received="), "got: {text}");
}
