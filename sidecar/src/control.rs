// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The local control socket: an NDJSON request/response server plus a
//! server-to-client event stream, sharing one Unix domain socket.
//!
//! A client's first control message picks the channel. To open a data channel it
//! sends `tunnel.open`; on `ok`, the same socket connection flips to raw byte
//! passthrough for the rest of its life (transport spec 2.2). Control RPC and
//! data never interleave on one connection.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use anyhow::{Context, Result};
use serde::Deserialize;
use serde_json::json;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::sync::broadcast::error::RecvError;
use tokio::sync::broadcast::Receiver;
use tokio::sync::{Mutex, Notify};
use tracing::{debug, warn};

use crate::error::{Code, ControlError};
use crate::node::{ControlStream, Role, Sidecar, GRACEFUL_CLOSE};
use crate::protocol::{err_line, ok_line, HelloResult, NodeAddrWire, Request, PROTOCOL_VERSION};
use crate::routing::AppStreamKind;
use crate::SIDECAR_VERSION;

/// The 1 MiB control-frame ceiling (transport spec 2.2 and the section 10
/// constants table). A client that streams past this without a newline is
/// rejected rather than buffered unbounded, so it cannot drive the sidecar to
/// OOM and take the whole transport down.
const MAX_CONTROL_FRAME: usize = 1 << 20;

/// One framing outcome from the bounded control reader.
enum Frame {
    /// A complete newline-delimited line (terminator still attached).
    Line(String),
    /// The peer streamed past the 1 MiB ceiling with no line terminator.
    Oversize,
    /// End of stream.
    Eof,
}

/// Read one newline-delimited control frame, bounded to [`MAX_CONTROL_FRAME`].
///
/// The read is capped at one byte past the ceiling so an exactly-1-MiB frame
/// (content plus its newline) is still accepted while anything larger is caught
/// and reported as [`Frame::Oversize`] instead of growing the buffer without
/// limit (transport spec 2.2).
async fn read_control_frame<R>(reader: &mut R) -> Result<Frame>
where
    R: tokio::io::AsyncBufRead + Unpin,
{
    let mut buf = Vec::new();
    let limit = MAX_CONTROL_FRAME as u64 + 1;
    let n = reader.take(limit).read_until(b'\n', &mut buf).await?;
    if n == 0 {
        return Ok(Frame::Eof);
    }
    if !buf.ends_with(b"\n") && buf.len() as u64 >= limit {
        return Ok(Frame::Oversize);
    }
    let text = String::from_utf8(buf).context("control frame is not valid UTF-8")?;
    Ok(Frame::Line(text))
}

/// Params for `tunnel.open` (dialer side).
#[derive(Debug, Deserialize)]
struct TunnelOpenParams {
    node_id: String,
    #[serde(default)]
    node_addr: Option<NodeAddrWire>,
    /// Explicit data-plane ALPN (transport spec 8.3); absent uses the default.
    #[serde(default)]
    alpn: Option<String>,
}

/// Params for `control.open` (dialer side, tools.md section 3).
///
/// The phone may send an `alpn` field, but it is deliberately not modeled: the
/// app-control plane pins [`crate::CTRL_ALPN`], so any `alpn` is ignored and does
/// not select the protocol.
#[derive(Debug, Deserialize)]
struct ControlOpenParams {
    node_id: String,
    #[serde(default)]
    node_addr: Option<NodeAddrWire>,
}

/// Params for `control.attach` (listener side).
///
/// `alpn` picks which plane's next stream to take: absent (or `null`) is the
/// app-control plane, so callers from before the sync ALPN are unchanged.
#[derive(Debug, Default, Deserialize)]
struct ControlAttachParams {
    #[serde(default)]
    alpn: Option<String>,
}

/// Parse `control.attach` params into the stream kind to wait for.
///
/// Absent params, an absent `alpn`, and `"alpn": null` all mean
/// [`AppStreamKind::Ctrl`]. Any value other than the two served app ALPNs is
/// `bad_params`: the data and pairing planes are never handed out this way.
fn attach_kind(params: &serde_json::Value) -> Result<AppStreamKind, ControlError> {
    let parsed: ControlAttachParams = if params.is_null() {
        ControlAttachParams::default()
    } else {
        serde_json::from_value(params.clone())
            .map_err(|e| ControlError::new(Code::BadParams, format!("control.attach: {e}")))?
    };
    match parsed.alpn.as_deref() {
        None => Ok(AppStreamKind::Ctrl),
        Some(alpn) => AppStreamKind::from_alpn(alpn).ok_or_else(|| {
            ControlError::new(
                Code::BadParams,
                format!("control.attach: alpn must be sotto/ctrl/1 or sotto/sync/1, got {alpn:?}"),
            )
        }),
    }
}

/// Params for `trust.revoke`.
#[derive(Debug, Deserialize)]
struct RevokeParams {
    node_id: String,
}

/// Params for `trust.rename`.
#[derive(Debug, Deserialize)]
struct RenameParams {
    node_id: String,
    label: String,
}

/// The longest label `trust.rename` accepts, in characters (transport spec 5.5).
///
/// The label is human-chosen and lands in a JSON file every inbound connection
/// reads, so the edit path keeps it to something a device list can render. This is
/// a usability bound, not a security control: the pairing path writes its own label
/// unbounded, and neither label grants anything.
const MAX_LABEL_CHARS: usize = 120;

/// Params for `pair.offer` (listener side).
#[derive(Debug, Default, Deserialize)]
struct PairOfferParams {
    #[serde(default)]
    label: String,
    /// Optional override for the offer window in seconds (transport spec 4.4).
    #[serde(default)]
    window_s: Option<u64>,
}

/// Params for `pair.accept` (dialer side).
#[derive(Debug, Deserialize)]
struct PairAcceptParams {
    ticket: String,
    #[serde(default)]
    label: String,
}

/// Params for `pair.confirm`.
#[derive(Debug, Deserialize)]
struct PairConfirmParams {
    #[serde(rename = "match")]
    matched: bool,
}

/// Bind the control socket and serve clients until cancelled.
///
/// Arguments:
///     socket_path: Filesystem path for the Unix domain socket. Any stale file is
///         removed first; the new socket is created with `0600` permissions.
///     sidecar: The shared endpoint and state.
pub async fn serve(socket_path: PathBuf, sidecar: Arc<Sidecar>) -> Result<()> {
    if socket_path.exists() {
        std::fs::remove_file(&socket_path)
            .with_context(|| format!("removing stale socket {}", socket_path.display()))?;
    }
    if let Some(parent) = socket_path.parent() {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("creating socket directory {}", parent.display()))?;
        // Pin the socket's directory to `0700` before the bind. `bind` creates the
        // socket at the umask-derived mode, and the chmod to `0600` only lands
        // afterward; a `0700` parent keeps any other principal out of the socket
        // during that window, since the socket is the whole trust boundary
        // (transport spec 2.2).
        set_dir_owner_only(parent)?;
    }
    let listener = UnixListener::bind(&socket_path)
        .with_context(|| format!("binding socket {}", socket_path.display()))?;
    set_owner_only(&socket_path)?;

    loop {
        let (stream, _) = listener
            .accept()
            .await
            .context("accepting control client")?;
        let sidecar = Arc::clone(&sidecar);
        tokio::spawn(async move {
            if let Err(e) = handle_conn(stream, sidecar).await {
                debug!(error = %e, "control connection ended");
            }
        });
    }
}

/// Handle one control connection up to the point it identifies itself.
///
/// The connection subscribes to the event stream immediately, so an event emitted
/// while the identifying request is being dispatched (for example the dialer's own
/// `pairing.sas`, emitted inside `pair.accept`) is buffered rather than lost. But
/// nothing is written to the socket from that subscription until the connection has
/// proven to be a control channel by sending a non-`tunnel.open` request. A data
/// connection sends `tunnel.open` as its first frame and is upgraded to raw
/// passthrough with sole ownership of the write half, so no broadcast event can ever
/// be written ahead of the `tunnel.open` response (which the client's tunnel reader
/// would misparse as the response). Once a control request is answered, the
/// connection hands off to [`serve_control`], which forwards buffered and subsequent
/// events for the rest of its life.
async fn handle_conn(stream: UnixStream, sidecar: Arc<Sidecar>) -> Result<()> {
    // Subscribe before reading the first frame so no event emitted during the
    // dispatch of the identifying request is dropped. The receiver only buffers
    // until `serve_control` starts draining it; a data connection drops it unread.
    let event_rx = sidecar.subscribe_events();
    let (read_half, mut write_half) = stream.into_split();
    let mut reader = BufReader::new(read_half);

    loop {
        let line = match read_control_frame(&mut reader).await? {
            Frame::Eof => return Ok(()),
            Frame::Oversize => {
                let err =
                    ControlError::new(Code::BadParams, "control frame exceeds the 1 MiB maximum");
                let _ = write_owned(&mut write_half, &err_line("", &err)).await;
                // The stream is desynced past the oversized frame; close it.
                return Ok(());
            }
            Frame::Line(line) => line,
        };
        let trimmed = line.trim_end();
        if trimmed.is_empty() {
            continue;
        }
        let req: Request = match serde_json::from_str(trimmed) {
            Ok(req) => req,
            Err(e) => {
                let err = ControlError::new(Code::BadParams, format!("invalid request: {e}"));
                write_owned(&mut write_half, &err_line("", &err)).await?;
                continue;
            }
        };

        if is_passthrough_method(&req.method) {
            // A passthrough connection forwards no events; the subscription is
            // dropped here.
            return upgrade(req, reader, write_half, sidecar).await;
        }

        // A control request identifies this connection as a control channel. Answer
        // it with sole ownership of the write half, then hand off to the event loop.
        let response = dispatch(&req, &sidecar).await;
        write_owned(&mut write_half, &response).await?;
        return serve_control(reader, write_half, event_rx, sidecar).await;
    }
}

/// Serve a connection that has identified as a control channel: forward events and
/// dispatch further requests until EOF or a `tunnel.open` upgrade.
async fn serve_control(
    mut reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    write_half: tokio::net::unix::OwnedWriteHalf,
    mut event_rx: Receiver<String>,
    sidecar: Arc<Sidecar>,
) -> Result<()> {
    let writer = Arc::new(Mutex::new(write_half));

    // Forward server-to-client events on this connection until it upgrades or
    // closes. Stopping is cooperative (a `Notify`, not an `abort`): the task only
    // breaks between whole-line writes, so a stop can never split an event line
    // across the `tunnel.open` upgrade response and desync the client's parser.
    let event_writer = Arc::clone(&writer);
    let stop_events = Arc::new(Notify::new());
    let event_stop = Arc::clone(&stop_events);
    let event_task = tokio::spawn(async move {
        loop {
            tokio::select! {
                biased;
                _ = event_stop.notified() => break,
                recv = event_rx.recv() => {
                    match recv {
                        Ok(line) => {
                            let mut w = event_writer.lock().await;
                            if w.write_all(line.as_bytes()).await.is_err() {
                                break;
                            }
                        }
                        // A lagged receiver dropped `n` events but the channel is
                        // still open: skip the gap and keep delivering, so a client
                        // that briefly fell behind does not go event-blind for the
                        // rest of the connection. Only a closed channel ends the task.
                        Err(RecvError::Lagged(n)) => {
                            debug!(dropped = n, "control event stream lagged");
                            continue;
                        }
                        Err(RecvError::Closed) => break,
                    }
                }
            }
        }
    });

    loop {
        let line = match read_control_frame(&mut reader).await? {
            Frame::Eof => break,
            Frame::Oversize => {
                let err =
                    ControlError::new(Code::BadParams, "control frame exceeds the 1 MiB maximum");
                let _ = write_line(&writer, &err_line("", &err)).await;
                // The stream is desynced past the oversized frame; close it.
                break;
            }
            Frame::Line(line) => line,
        };
        let trimmed = line.trim_end();
        if trimmed.is_empty() {
            continue;
        }
        let req: Request = match serde_json::from_str(trimmed) {
            Ok(req) => req,
            Err(e) => {
                let err = ControlError::new(Code::BadParams, format!("invalid request: {e}"));
                write_line(&writer, &err_line("", &err)).await?;
                continue;
            }
        };

        if is_passthrough_method(&req.method) {
            // Upgrade this connection to raw passthrough. Signal the event task to
            // stop cooperatively and wait for it to finish (so it cannot interleave
            // a partial event line with the upgrade response), then reclaim sole
            // ownership of the write half.
            stop_events.notify_one();
            let _ = event_task.await;
            let write_half = match Arc::try_unwrap(writer) {
                Ok(mutex) => mutex.into_inner(),
                Err(_) => return Ok(()),
            };
            return upgrade(req, reader, write_half, sidecar).await;
        }

        let response = dispatch(&req, &sidecar).await;
        write_line(&writer, &response).await?;
    }

    stop_events.notify_one();
    let _ = event_task.await;
    Ok(())
}

/// Dispatch a non-data control method to its response line.
async fn dispatch(req: &Request, sidecar: &Arc<Sidecar>) -> String {
    match req.method.as_str() {
        "hello" => ok_line(
            &req.id,
            serde_json::to_value(HelloResult {
                protocol_version: PROTOCOL_VERSION,
                role: sidecar.role().as_str().to_string(),
                node_id: sidecar.node_id(),
                sidecar_version: SIDECAR_VERSION.to_string(),
                tcp_port: 0,
            })
            .unwrap_or_else(|_| json!({})),
        ),
        "node.info" => ok_line(
            &req.id,
            serde_json::to_value(sidecar.node_info()).unwrap_or_else(|_| json!({})),
        ),
        "status" => ok_line(
            &req.id,
            serde_json::to_value(sidecar.status().await).unwrap_or_else(|_| json!({})),
        ),
        "trust.list" => {
            let peers = {
                let store = sidecar_trust(sidecar).await;
                serde_json::to_value(store.list()).unwrap_or_else(|_| json!([]))
            };
            ok_line(&req.id, json!({ "peers": peers }))
        }
        "trust.rename" => match serde_json::from_value::<RenameParams>(req.params.clone()) {
            Ok(params) => {
                let label = params.label.trim();
                if label.is_empty() || label.chars().count() > MAX_LABEL_CHARS {
                    err_line(
                        &req.id,
                        &ControlError::new(
                            Code::BadParams,
                            format!("label must be 1 to {MAX_LABEL_CHARS} characters"),
                        ),
                    )
                } else {
                    let renamed = {
                        let mut store = sidecar_trust(sidecar).await;
                        store.rename(&params.node_id, label)
                    };
                    match renamed {
                        Ok(true) => {
                            ok_line(&req.id, json!({"node_id": params.node_id, "label": label}))
                        }
                        Ok(false) => {
                            err_line(&req.id, &ControlError::new(Code::NotPaired, "no such peer"))
                        }
                        Err(e) => {
                            err_line(&req.id, &ControlError::new(Code::Internal, e.to_string()))
                        }
                    }
                }
            }
            Err(e) => err_line(
                &req.id,
                &ControlError::new(Code::BadParams, format!("trust.rename: {e}")),
            ),
        },
        "trust.revoke" => match serde_json::from_value::<RevokeParams>(req.params.clone()) {
            Ok(params) => match sidecar.revoke_peer(&params.node_id).await {
                Ok((true, torn_down)) => ok_line(
                    &req.id,
                    json!({"revoked_node_id": params.node_id, "torn_down": torn_down}),
                ),
                Ok((false, _)) => {
                    err_line(&req.id, &ControlError::new(Code::NotPaired, "no such peer"))
                }
                Err(e) => err_line(&req.id, &ControlError::new(Code::Internal, e.to_string())),
            },
            Err(e) => err_line(
                &req.id,
                &ControlError::new(Code::BadParams, format!("trust.revoke: {e}")),
            ),
        },
        "pair.offer" => match serde_json::from_value::<PairOfferParams>(req.params.clone()) {
            Ok(params) => match sidecar.pair_offer(params.label, params.window_s).await {
                Ok(result) => ok_line(&req.id, result),
                Err(e) => err_line(&req.id, &e),
            },
            Err(e) => err_line(
                &req.id,
                &ControlError::new(Code::BadParams, format!("pair.offer: {e}")),
            ),
        },
        "pair.accept" => match serde_json::from_value::<PairAcceptParams>(req.params.clone()) {
            Ok(params) => match sidecar.pair_accept(&params.ticket, params.label).await {
                Ok(result) => ok_line(&req.id, result),
                Err(e) => err_line(&req.id, &e),
            },
            Err(e) => err_line(
                &req.id,
                &ControlError::new(Code::BadParams, format!("pair.accept: {e}")),
            ),
        },
        "pair.confirm" => match serde_json::from_value::<PairConfirmParams>(req.params.clone()) {
            Ok(params) => match sidecar.pair_confirm(params.matched).await {
                Ok(result) => ok_line(&req.id, result),
                Err(e) => err_line(&req.id, &e),
            },
            Err(e) => err_line(
                &req.id,
                &ControlError::new(Code::BadParams, format!("pair.confirm: {e}")),
            ),
        },
        "pair.cancel" => match sidecar.pair_cancel().await {
            Ok(result) => ok_line(&req.id, result),
            Err(e) => err_line(&req.id, &e),
        },
        _ => err_line(
            &req.id,
            &ControlError::new(
                Code::UnknownMethod,
                format!("unknown method: {}", req.method),
            ),
        ),
    }
}

/// Lock and return the shared trust store guard.
async fn sidecar_trust(
    sidecar: &Arc<Sidecar>,
) -> tokio::sync::MutexGuard<'_, crate::trust::TrustStore> {
    sidecar.trust_store().lock().await
}

/// Whether a method upgrades its local connection to raw byte passthrough.
///
/// All three answer once on the NDJSON socket, then flip the same connection to
/// opaque passthrough for the rest of its life: `tunnel.open` bridges the data
/// plane (or, with an explicit `alpn`, any plane the dialer names, which is how the
/// phone opens a sync stream), `control.open` bridges the app-control plane
/// (tools.md section 3), and `control.attach` hands the listener the next
/// app-control or sync stream (its `alpn` param picks which).
fn is_passthrough_method(method: &str) -> bool {
    matches!(method, "tunnel.open" | "control.open" | "control.attach")
}

/// Dispatch a passthrough method to its upgrade handler. The caller has already
/// reclaimed sole ownership of the write half.
async fn upgrade(
    req: Request,
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    write_half: tokio::net::unix::OwnedWriteHalf,
    sidecar: Arc<Sidecar>,
) -> Result<()> {
    match req.method.as_str() {
        "control.open" => upgrade_control_open(req, reader, write_half, sidecar).await,
        "control.attach" => upgrade_control_attach(req, reader, write_half, sidecar).await,
        _ => upgrade_tunnel(req, reader, write_half, sidecar).await,
    }
}

/// Open an app-control stream to a peer (dialer side, tools.md section 3), then
/// relay the local socket to it as opaque bytes.
///
/// The phone calls this. The response carries only `direct`; the endpoints frame
/// their own messages, so the sidecar never touches the payload after the `ok`.
async fn upgrade_control_open(
    req: Request,
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    mut write_half: tokio::net::unix::OwnedWriteHalf,
    sidecar: Arc<Sidecar>,
) -> Result<()> {
    if sidecar.role() != Role::Dial {
        let err = ControlError::new(Code::UnknownMethod, "control.open is dialer-only");
        write_owned(&mut write_half, &err_line(&req.id, &err)).await?;
        return Ok(());
    }

    let params: ControlOpenParams = match serde_json::from_value(req.params.clone()) {
        Ok(p) => p,
        Err(e) => {
            let err = ControlError::new(Code::BadParams, format!("control.open: {e}"));
            write_owned(&mut write_half, &err_line(&req.id, &err)).await?;
            return Ok(());
        }
    };

    let stream = match sidecar
        .open_control_stream(&params.node_id, params.node_addr)
        .await
    {
        Ok(s) => s,
        Err(e) => {
            write_owned(&mut write_half, &err_line(&req.id, &e)).await?;
            return Ok(());
        }
    };

    let response = ok_line(&req.id, json!({"direct": stream.direct}));
    write_owned(&mut write_half, &response).await?;

    passthrough_control(stream, reader, write_half).await
}

/// Surface the next accepted inbound app-level stream (listener side), then relay
/// the local socket to it as opaque bytes.
///
/// The Mac orchestrator calls this. `params.alpn` picks the plane: absent is the
/// app-control plane (tools.md section 3), `"sotto/sync/1"` the replication plane
/// (sync.md section 2), and each only ever yields its own kind of stream. It
/// blocks until a phone stream arrives, then answers with the verified peer
/// NodeId, `direct`, and the `alpn` it attached for before flipping to raw.
///
/// While it waits it also watches the local client: if the client hangs up (an
/// orchestrator attach that timed out and closed its socket), the wait ends
/// without taking a stream, so an abandoned attach never swallows the next phone
/// stream that a live attach is waiting for.
async fn upgrade_control_attach(
    req: Request,
    mut reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    mut write_half: tokio::net::unix::OwnedWriteHalf,
    sidecar: Arc<Sidecar>,
) -> Result<()> {
    if sidecar.role() != Role::Listen {
        let err = ControlError::new(Code::UnknownMethod, "control.attach is listener-only");
        write_owned(&mut write_half, &err_line(&req.id, &err)).await?;
        return Ok(());
    }

    let kind = match attach_kind(&req.params) {
        Ok(kind) => kind,
        Err(e) => {
            write_owned(&mut write_half, &err_line(&req.id, &e)).await?;
            return Ok(());
        }
    };

    // `biased` so a client that left is noticed before a stream that became ready
    // at the same moment is taken. Both branches are cancel-safe: losing the race
    // drops the accept future, which takes no stream.
    let taken = tokio::select! {
        biased;
        () = local_client_left(&mut reader) => None,
        stream = sidecar.accept_app_stream(kind) => Some(stream),
    };
    let stream = match taken {
        None => {
            debug!(
                alpn = kind.as_str(),
                "control.attach client left before a stream arrived"
            );
            return Ok(());
        }
        Some(Ok(s)) => s,
        Some(Err(e)) => {
            write_owned(&mut write_half, &err_line(&req.id, &e)).await?;
            return Ok(());
        }
    };

    let node_id = stream.peer_node_id().to_string();
    let response = ok_line(
        &req.id,
        json!({"node_id": node_id, "direct": stream.direct, "alpn": kind.as_str()}),
    );
    // Remaining window: a client that leaves after the stream is taken but before
    // this line is written fails the write, the stream is dropped, and the phone
    // redials.
    write_owned(&mut write_half, &response).await?;

    passthrough_control(stream, reader, write_half).await
}

/// Resolve once the local client has hung up (end of stream or a read error).
///
/// End of stream is what a half-close of the client's write side looks like too,
/// so a client that shuts down its write half while it waits is treated as gone:
/// a `control.attach` consumer must keep its write side open until the answer
/// arrives (transport spec 2.6).
///
/// Uses `fill_buf`, which consumes nothing, so any bytes the client sent early stay
/// buffered for the passthrough. A client that does send early has evidently not
/// left, so from then on this simply never resolves rather than spinning on the
/// already-buffered bytes.
async fn local_client_left(reader: &mut BufReader<tokio::net::unix::OwnedReadHalf>) {
    match reader.fill_buf().await {
        Ok([]) | Err(_) => {}
        Ok(_) => std::future::pending::<()>().await,
    }
}

/// Relay the local socket to a peer control stream as OPAQUE bytes.
///
/// The endpoints (the phone client and the orchestrator) already length-prefix
/// their own frames at the local socket, so bytes are copied verbatim between the
/// socket and the raw iroh halves. The stream is NOT re-framed through
/// [`ControlStream::send_frame`] / [`ControlStream::recv_frame`], which would add
/// a second length prefix and desync both endpoints. Unlike a data tunnel there is
/// no active-tunnel gauge: a control stream is not a data tunnel.
async fn passthrough_control(
    stream: ControlStream,
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    write_half: tokio::net::unix::OwnedWriteHalf,
) -> Result<()> {
    // The `LiveGuard` (present on a listener-held stream) is bound for the whole
    // relay so `trust.revoke` can still tear the connection down (transport 5.3).
    let (conn, live, send, recv) = stream.into_raw();
    let mut client = tokio::io::join(reader, write_half);
    let mut peer = tokio::io::join(recv, send);
    if let Err(e) = tokio::io::copy_bidirectional(&mut client, &mut peer).await {
        warn!(error = %e, "control passthrough ended with error");
    }

    // Let the peer drain any finished-stream bytes and close the connection before
    // we drop it, mirroring the data tunnel's graceful-close guard so a final frame
    // is not truncated. Release the revocation guard only after the copy ends.
    drop(peer);
    drop(live);
    let _ = tokio::time::timeout(GRACEFUL_CLOSE, conn.closed()).await;
    Ok(())
}

/// Perform a `tunnel.open` and bridge the socket to the iroh stream.
///
/// This connection owns the write half outright (the event-forwarding task was
/// stopped before the call), so no lock is needed for the upgrade response or the
/// passthrough.
async fn upgrade_tunnel(
    req: Request,
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    mut write_half: tokio::net::unix::OwnedWriteHalf,
    sidecar: Arc<Sidecar>,
) -> Result<()> {
    if sidecar.role() != Role::Dial {
        let err = ControlError::new(Code::UnknownMethod, "tunnel.open is dialer-only");
        write_owned(&mut write_half, &err_line(&req.id, &err)).await?;
        return Ok(());
    }

    let params: TunnelOpenParams = match serde_json::from_value(req.params.clone()) {
        Ok(p) => p,
        Err(e) => {
            let err = ControlError::new(Code::BadParams, format!("tunnel.open: {e}"));
            write_owned(&mut write_half, &err_line(&req.id, &err)).await?;
            return Ok(());
        }
    };

    let is_data = sidecar.is_data_alpn(params.alpn.as_deref());
    let tunnel = match sidecar
        .open_tunnel(&params.node_id, params.node_addr, params.alpn.as_deref())
        .await
    {
        Ok(t) => t,
        Err(e) => {
            write_owned(&mut write_half, &err_line(&req.id, &e)).await?;
            return Ok(());
        }
    };

    let response = ok_line(
        &req.id,
        json!({"direct": tunnel.direct, "relay_url": tunnel.relay_url}),
    );
    write_owned(&mut write_half, &response).await?;

    // From here the socket is raw passthrough: client bytes to the iroh stream and
    // iroh bytes back. The sidecar imposes no framing; the carried HTTP frames
    // itself. `copy_bidirectional` propagates a half-close on either side, which a
    // backend that frames by EOF and SSE responses both depend on.
    // Only a data tunnel counts toward `status.active_tunnels`; a stream on another
    // ALPN (the phone's sync stream) is not a data tunnel (transport spec 2.6).
    let _guard = is_data.then(|| sidecar.tunnel_guard());
    let (conn, send, recv) = tunnel.into_stream();
    let mut client = tokio::io::join(reader, write_half);
    let mut peer = tokio::io::join(recv, send);
    if let Err(e) = tokio::io::copy_bidirectional(&mut client, &mut peer).await {
        warn!(error = %e, "tunnel passthrough ended with error");
    }

    // Let the listener drain any finished-stream bytes and close the connection
    // before we drop it. Dropping an iroh Connection closes it immediately, which
    // can truncate finished-stream data the peer has not yet read. This mirrors
    // the listener's own graceful-close guard (node.rs), so a still-in-flight
    // upload is not reset when the backend finishes first.
    drop(peer);
    let _ = tokio::time::timeout(GRACEFUL_CLOSE, conn.closed()).await;
    Ok(())
}

/// Write one whole NDJSON line to an owned write half.
async fn write_owned(write_half: &mut tokio::net::unix::OwnedWriteHalf, line: &str) -> Result<()> {
    write_half.write_all(line.as_bytes()).await?;
    write_half.flush().await?;
    Ok(())
}

/// Write one whole NDJSON line under the shared writer lock.
async fn write_line(
    writer: &Arc<Mutex<tokio::net::unix::OwnedWriteHalf>>,
    line: &str,
) -> Result<()> {
    let mut w = writer.lock().await;
    w.write_all(line.as_bytes()).await?;
    w.flush().await?;
    Ok(())
}

#[cfg(unix)]
fn set_owner_only(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))
        .with_context(|| format!("chmod 0600 {}", path.display()))
}

#[cfg(not(unix))]
fn set_owner_only(_path: &Path) -> Result<()> {
    Ok(())
}

#[cfg(unix)]
fn set_dir_owner_only(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700))
        .with_context(|| format!("chmod 0700 {}", path.display()))
}

#[cfg(not(unix))]
fn set_dir_owner_only(_path: &Path) -> Result<()> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn attach_kind_defaults_to_ctrl_and_refuses_other_alpns() {
        assert_eq!(
            attach_kind(&serde_json::Value::Null).unwrap(),
            AppStreamKind::Ctrl
        );
        assert_eq!(attach_kind(&json!({})).unwrap(), AppStreamKind::Ctrl);
        assert_eq!(
            attach_kind(&json!({"alpn": null})).unwrap(),
            AppStreamKind::Ctrl
        );
        assert_eq!(
            attach_kind(&json!({"alpn": "sotto/ctrl/1"})).unwrap(),
            AppStreamKind::Ctrl
        );
        assert_eq!(
            attach_kind(&json!({"alpn": "sotto/sync/1"})).unwrap(),
            AppStreamKind::Sync
        );
        for bad in [
            json!({"alpn": "sotto/data/1"}),
            json!({"alpn": "sotto/pair/1"}),
            json!({"alpn": ""}),
            json!({"alpn": 1}),
            json!("sotto/sync/1"),
        ] {
            assert_eq!(
                attach_kind(&bad).unwrap_err().code(),
                Code::BadParams,
                "{bad}"
            );
        }
    }

    #[tokio::test]
    async fn reads_a_complete_line() {
        let mut reader: &[u8] = b"{\"id\":\"1\"}\n";
        match read_control_frame(&mut reader).await.unwrap() {
            Frame::Line(line) => assert_eq!(line, "{\"id\":\"1\"}\n"),
            _ => panic!("expected a complete line"),
        }
    }

    #[tokio::test]
    async fn empty_stream_is_eof() {
        let mut reader: &[u8] = b"";
        assert!(matches!(
            read_control_frame(&mut reader).await.unwrap(),
            Frame::Eof
        ));
    }

    #[tokio::test]
    async fn a_frame_past_the_ceiling_is_rejected() {
        // More than 1 MiB with no line terminator must be caught, not buffered.
        let big = vec![b'a'; MAX_CONTROL_FRAME + 10];
        let mut reader: &[u8] = &big;
        assert!(matches!(
            read_control_frame(&mut reader).await.unwrap(),
            Frame::Oversize
        ));
    }

    #[tokio::test]
    async fn a_frame_at_the_ceiling_is_accepted() {
        // Exactly 1 MiB (content plus its newline) is still a valid frame.
        let mut data = vec![b'a'; MAX_CONTROL_FRAME - 1];
        data.push(b'\n');
        let mut reader: &[u8] = &data;
        assert!(matches!(
            read_control_frame(&mut reader).await.unwrap(),
            Frame::Line(_)
        ));
    }
}
