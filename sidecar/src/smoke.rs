// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The packaged connectivity smoke gate (transport spec section 9).
//!
//! This is the executable form of the Phase 0 exit criterion: "phone and Mac
//! dialing each other by public key over a direct encrypted link, with relay
//! fallback, reaching a test service from anywhere". The harness drives the
//! **packaged binary**, not in-process endpoints: it spawns real `listen`, `dial`,
//! and intruder sidecar processes, talks to each over its own control socket, and
//! bridges the listener to a trivial loopback test service. That covers the CLI
//! surface, key persistence across an actual process restart, and the local-socket
//! protocol, none of which an in-process test exercises.
//!
//! The eight steps of transport spec 9.1, in order:
//!
//! 1. **Identity.** Both sidecars start cold, mint and persist a NodeId, and a
//!    restart yields the same NodeId.
//! 2. **Pairing.** `pair.offer` / `pair.accept` derive identical SAS digits on both
//!    ends, `pair.confirm` on both, and each trust store gains the other's NodeId.
//! 3. **Allowlist enforcement (negative).** A third, unpaired sidecar's
//!    `tunnel.open` is rejected with `peer_not_allowed` and the listener emits no
//!    `tunnel.accepted`. The same intruder dialing the sync ALPN is refused the
//!    same way, and a sync consumer attached on the listener receives zero bytes.
//! 4. **Tunnel plus a test service.** The dialer `GET /health` over the tunnel and
//!    receives the service's body byte for byte.
//! 5. **Streaming passthrough.** An SSE response arrives as separate `data:`
//!    chunks in order, spread over time, proving the tunnel neither buffers nor
//!    reframes.
//! 6. **Relay fallback.** Opt-in ([`SmokeOptions::relay_url`]): the pair completes
//!    a tunnel rendezvoused through a self-hosted relay.
//! 7. **Direct upgrade.** The tunnel reports `direct = true` within a bounded
//!    settle time.
//! 8. **Revocation.** `trust.revoke` with a live tunnel and a live sync stream
//!    open (the sync stream first carries a frame each way through
//!    `control.attach {"alpn": "sotto/sync/1"}`) tears both down
//!    (`torn_down >= 2`), and the next `tunnel.open` on either ALPN returns
//!    `peer_revoked`.
//!
//! Steps 1 to 5 and 8 ([`REQUIRED_STEPS`]) are deterministic on a single host and
//! are the required green gate. Step 6 needs a relay the harness cannot start
//! itself and is skipped when none is configured. Step 7 is best-effort
//! (`xfail-allowed`) unless [`SmokeOptions::require_direct`] is set for the
//! manual/staging run (transport spec 9.2).

use std::collections::VecDeque;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Context, Result};
use serde::Serialize;
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, UnixStream};
use tokio::process::{Child, Command};

use crate::trust::TrustStore;

/// The step numbers that are deterministic on a single host and required green
/// (transport spec 9.2).
pub const REQUIRED_STEPS: &[u8] = &[1, 2, 3, 4, 5, 8];

/// The test service's health body, asserted byte for byte by step 4.
pub const HEALTH_BODY: &[u8] = br#"{"status":"ok","service":"sotto-smoke"}"#;

/// The SSE payloads the test service emits, one per pull, in order.
const STREAM_FRAMES: &[&str] = &["chunk-1", "chunk-2", "chunk-3", STREAM_DONE];

/// The terminating SSE payload (the shape the orchestrator's own stream ends
/// with, api.md section 7).
const STREAM_DONE: &str = "[DONE]";

/// How long step 5 waits for any one SSE frame. A tunnel that buffered the whole
/// response deadlocks the lock-step exchange, and this turns that into a named
/// failure well inside the step deadline.
const STREAM_FRAME_TIMEOUT: Duration = Duration::from_secs(15);

/// How long step 3 watches the listener's event stream to prove no
/// `tunnel.accepted` is announced for the rejected peer.
const NEGATIVE_EVENT_WINDOW: Duration = Duration::from_millis(750);

/// How long step 7 lets a path settle before deciding it did not go direct.
const DIRECT_SETTLE: Duration = Duration::from_secs(5);

/// How long step 8 waits for a revoked peer's live tunnel to be torn down.
const TEARDOWN_WINDOW: Duration = Duration::from_secs(10);

/// The sync ALPN as the local socket spells it (transport spec 10).
const SYNC_ALPN: &str = "sotto/sync/1";

/// Run counter making each default work directory unique within a process.
static NEXT_RUN: AtomicU64 = AtomicU64::new(0);

/// The verdict for one smoke step.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum StepStatus {
    /// The step ran and met its assertions.
    Pass,
    /// The step did not meet its assertions but is not required in this
    /// environment (transport spec 9.2 marks step 7 `xfail-allowed` in CI).
    Xfail,
    /// The step was not applicable, for example relay fallback with no relay.
    Skip,
    /// The step failed and the gate is red.
    Fail,
}

/// The outcome of one smoke step.
#[derive(Debug, Clone, Serialize)]
pub struct StepOutcome {
    /// The step number from transport spec 9.1.
    pub number: u8,
    /// The step's short name.
    pub name: &'static str,
    /// The verdict.
    pub status: StepStatus,
    /// What was observed, or why the step failed or was skipped.
    pub detail: String,
    /// Whether this step is part of the required green set (transport spec 9.2).
    pub required: bool,
}

/// The result of a whole smoke run.
#[derive(Debug, Clone, Serialize)]
pub struct SmokeReport {
    /// Every step of transport spec 9.1, in order.
    pub steps: Vec<StepOutcome>,
}

impl SmokeReport {
    /// The outcome of one step by its 9.1 number.
    pub fn step(&self, number: u8) -> Option<&StepOutcome> {
        self.steps.iter().find(|s| s.number == number)
    }

    /// Whether the gate is green: no step failed. A skipped or `xfail` step is
    /// not a failure (transport spec 9.2).
    pub fn ok(&self) -> bool {
        !self.steps.iter().any(|s| s.status == StepStatus::Fail)
    }

    /// The machine-readable form the CI script consumes.
    pub fn to_json(&self) -> String {
        json!({"ok": self.ok(), "steps": self.steps}).to_string()
    }

    /// A human-readable step-by-step summary.
    pub fn render(&self) -> String {
        let mut out = String::from("sotto-sidecar connectivity smoke (transport spec 9.1)\n");
        for step in &self.steps {
            let tag = match step.status {
                StepStatus::Pass => "PASS",
                StepStatus::Xfail => "XFAIL",
                StepStatus::Skip => "SKIP",
                StepStatus::Fail => "FAIL",
            };
            out.push_str(&format!(
                "  {} {:5} {}: {}\n",
                step.number, tag, step.name, step.detail
            ));
        }
        out.push_str(if self.ok() {
            "gate: PASS\n"
        } else {
            "gate: FAIL\n"
        });
        out
    }
}

/// How to run the smoke gate.
#[derive(Debug, Clone)]
pub struct SmokeOptions {
    /// The `sotto-sidecar` binary the harness spawns for each node.
    pub binary: PathBuf,
    /// Where to keep node state; a per-process temp directory when absent.
    pub work_dir: Option<PathBuf>,
    /// A self-hosted relay URL. Absent skips step 6 (transport spec 9.2).
    pub relay_url: Option<String>,
    /// Require step 7 to observe a direct path rather than allowing `xfail`.
    pub require_direct: bool,
    /// Require step 6's tunnel to actually be relayed (`direct = false`). Only
    /// meaningful where the two peers cannot reach each other directly, so it is
    /// off for a single-host run.
    pub require_relay_path: bool,
    /// Keep the work directory after the run for post-mortem inspection.
    pub keep_work_dir: bool,
    /// Deadline for any single step.
    pub step_timeout: Duration,
}

impl Default for SmokeOptions {
    fn default() -> Self {
        Self {
            binary: PathBuf::from("sotto-sidecar"),
            work_dir: None,
            relay_url: None,
            require_direct: false,
            require_relay_path: false,
            keep_work_dir: false,
            step_timeout: Duration::from_secs(60),
        }
    }
}

/// Run the connectivity smoke gate and return its report.
///
/// Every step's failure is captured in the report rather than returned as an
/// error, so the caller always gets a verdict; the `Err` arm is reserved for the
/// harness failing to start at all (a work directory it cannot create, a test
/// service it cannot bind).
///
/// Arguments:
///     options: Binary, work directory, relay policy, and per-step deadline.
///
/// Returns:
///     The [`SmokeReport`] for the run.
pub async fn run(options: SmokeOptions) -> Result<SmokeReport> {
    let owns_work_dir = options.work_dir.is_none();
    let work_dir = match &options.work_dir {
        Some(dir) => dir.clone(),
        None => {
            // Unique per run, not just per process: two concurrent runs in one
            // process (the gate's own tests) must not share a work directory.
            let run = NEXT_RUN.fetch_add(1, Ordering::SeqCst);
            std::env::temp_dir().join(format!("sotto-smoke-{}-{run}", std::process::id()))
        }
    };
    if owns_work_dir && work_dir.exists() {
        let _ = std::fs::remove_dir_all(&work_dir);
    }
    std::fs::create_dir_all(&work_dir)
        .with_context(|| format!("creating smoke work dir {}", work_dir.display()))?;

    let keep = options.keep_work_dir;
    let mut harness = Harness::new(options, work_dir.clone()).await?;
    let report = harness.run_steps().await;
    harness.shutdown().await;
    if owns_work_dir && !keep {
        let _ = std::fs::remove_dir_all(&work_dir);
    }
    Ok(report)
}

/// The short name of a step, from transport spec 9.1.
fn step_name(number: u8) -> &'static str {
    match number {
        1 => "identity",
        2 => "pairing",
        3 => "allowlist enforcement",
        4 => "tunnel and test service",
        5 => "streaming passthrough",
        6 => "relay fallback",
        7 => "direct upgrade",
        8 => "revocation",
        _ => "unknown",
    }
}

/// The running topology: three sidecar processes plus the loopback test service.
struct Harness {
    options: SmokeOptions,
    work_dir: PathBuf,
    offline_config: PathBuf,
    service: SocketAddr,
    listener: Node,
    dialer: Node,
    intruder: Node,
    relay_nodes: Vec<Node>,
    /// The dial hint that reaches the listener on loopback, learned in step 2.
    listener_hint: Value,
}

impl Harness {
    /// Lay out the work directory, write the offline config, and bind the test
    /// service. No sidecar process is started yet; step 1 owns the cold start.
    async fn new(options: SmokeOptions, work_dir: PathBuf) -> Result<Self> {
        let offline_config = work_dir.join("offline.toml");
        std::fs::write(&offline_config, "[relay]\nmode = \"disabled\"\n")
            .context("writing the offline sidecar config")?;
        let service = start_test_service().await?;

        let listener = Node::new(
            "listener",
            "listen",
            &work_dir,
            &offline_config,
            Some(service),
        )?;
        let dialer = Node::new("dialer", "dial", &work_dir, &offline_config, None)?;
        let intruder = Node::new("intruder", "dial", &work_dir, &offline_config, None)?;

        Ok(Self {
            options,
            work_dir,
            offline_config,
            service,
            listener,
            dialer,
            intruder,
            relay_nodes: Vec::new(),
            listener_hint: Value::Null,
        })
    }

    /// Run every step in order, bounded by the per-step deadline.
    ///
    /// A failed required step aborts the rest (they all depend on the topology it
    /// establishes), which are reported as "not run" rather than cascading a
    /// deadline wait each. Steps 6 and 7 stand alone, so a failure there never
    /// aborts the run.
    async fn run_steps(&mut self) -> SmokeReport {
        let mut steps: Vec<StepOutcome> = Vec::new();
        let mut aborted: Option<u8> = None;

        for number in 1..=8u8 {
            let required = REQUIRED_STEPS.contains(&number);
            let name = step_name(number);

            if let Some(failed) = aborted {
                steps.push(StepOutcome {
                    number,
                    name,
                    status: StepStatus::Fail,
                    detail: format!("not run: step {failed} failed"),
                    required,
                });
                continue;
            }
            if number == 6 && self.options.relay_url.is_none() {
                steps.push(StepOutcome {
                    number,
                    name,
                    status: StepStatus::Skip,
                    detail: "no relay configured; relay fallback needs a self-hosted \
                             iroh-relay (transport spec 9.2)"
                        .to_string(),
                    required,
                });
                continue;
            }

            let deadline = self.options.step_timeout;
            let outcome = match tokio::time::timeout(deadline, self.run_step(number)).await {
                Err(_) => Err(anyhow!("step deadline of {deadline:?} exceeded")),
                Ok(result) => result,
            };

            match outcome {
                Ok(detail) => steps.push(StepOutcome {
                    number,
                    name,
                    status: StepStatus::Pass,
                    detail,
                    required,
                }),
                Err(e) if number == 7 && !self.options.require_direct => steps.push(StepOutcome {
                    number,
                    name,
                    status: StepStatus::Xfail,
                    detail: format!("{e:#} (xfail-allowed: no --require-direct)"),
                    required,
                }),
                Err(e) => {
                    steps.push(StepOutcome {
                        number,
                        name,
                        status: StepStatus::Fail,
                        detail: format!("{e:#}"),
                        required,
                    });
                    if required {
                        aborted = Some(number);
                    }
                }
            }
        }

        SmokeReport { steps }
    }

    /// Dispatch one step by its 9.1 number.
    async fn run_step(&mut self, number: u8) -> Result<String> {
        match number {
            1 => self.step_identity().await,
            2 => self.step_pairing().await,
            3 => self.step_allowlist().await,
            4 => self.step_tunnel().await,
            5 => self.step_streaming().await,
            6 => self.step_relay().await,
            7 => self.step_direct().await,
            8 => self.step_revocation().await,
            _ => bail!("no such smoke step: {number}"),
        }
    }

    /// Step 1: cold start both sidecars, then prove a restart keeps the NodeId.
    async fn step_identity(&mut self) -> Result<String> {
        let binary = self.options.binary.clone();
        let deadline = self.options.step_timeout;

        let cold_listener = self.listener.start(&binary, deadline).await?;
        let cold_dialer = self.dialer.start(&binary, deadline).await?;
        for node in [&self.listener, &self.dialer] {
            assert_persisted_key(&node.state_dir)
                .with_context(|| format!("{} key persistence", node.label))?;
        }

        self.listener.stop().await;
        self.dialer.stop().await;

        let warm_listener = self.listener.start(&binary, deadline).await?;
        let warm_dialer = self.dialer.start(&binary, deadline).await?;

        if cold_listener != warm_listener {
            bail!("listener NodeId changed across restart: {cold_listener} -> {warm_listener}");
        }
        if cold_dialer != warm_dialer {
            bail!("dialer NodeId changed across restart: {cold_dialer} -> {warm_dialer}");
        }
        if cold_listener == cold_dialer {
            bail!("both sidecars minted the same NodeId {cold_listener}");
        }

        Ok(format!(
            "listener {} and dialer {} persisted across a restart",
            short(&cold_listener),
            short(&cold_dialer)
        ))
    }

    /// Step 2: drive the QR-ticket plus SAS handshake to mutual trust.
    async fn step_pairing(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;
        let mut listener_ctl = Control::connect(&self.listener.socket, deadline).await?;
        let mut dialer_ctl = Control::connect(&self.dialer.socket, deadline).await?;

        // Learn where the listener is reachable; every later dial reuses this hint.
        let info = listener_ctl
            .call("info", "node.info", json!({}), deadline)
            .await?;
        let advertised: Vec<String> = info["node_addr"]["direct_addresses"]
            .as_array()
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(str::to_string))
                    .collect()
            })
            .unwrap_or_default();
        self.listener_hint = loopback_hint(&self.listener.node_id, &advertised);
        if self.listener_hint["direct_addresses"]
            .as_array()
            .is_none_or(Vec::is_empty)
        {
            bail!("the listener advertised no dialable address: {advertised:?}");
        }

        let offer = listener_ctl
            .call(
                "offer",
                "pair.offer",
                json!({"label": "smoke-dialer"}),
                deadline,
            )
            .await?;
        let ticket = offer["ticket"].clone();

        let accept = dialer_ctl
            .call(
                "accept",
                "pair.accept",
                json!({"ticket": ticket, "label": "smoke-listener"}),
                deadline,
            )
            .await?;
        let dialer_sas = accept["sas"]
            .as_str()
            .ok_or_else(|| anyhow!("pair.accept returned no SAS: {accept}"))?
            .to_string();

        // Both ends must show the human the same digits; that is the whole
        // anti-interposer guarantee (transport spec 4.3).
        let dialer_event = dialer_ctl.event("pairing.sas", deadline).await?;
        let listener_event = listener_ctl.event("pairing.sas", deadline).await?;
        let listener_sas = listener_event["data"]["digits"]
            .as_str()
            .unwrap_or_default()
            .to_string();
        if dialer_event["data"]["digits"] != Value::String(dialer_sas.clone())
            || listener_sas != dialer_sas
        {
            bail!("SAS digits differ: listener {listener_sas:?} vs dialer {dialer_sas:?}");
        }

        // Confirm is symmetric: each side blocks until the peer answers, so both
        // requests must be in flight before either response is read.
        let confirm = json!({"id": "confirm", "method": "pair.confirm", "params": {"match": true}});
        listener_ctl.send(&confirm).await?;
        dialer_ctl.send(&confirm).await?;
        let listener_confirm = listener_ctl.response("confirm", deadline).await?;
        let dialer_confirm = dialer_ctl.response("confirm", deadline).await?;
        if listener_confirm["ok"] != Value::Bool(true) || dialer_confirm["ok"] != Value::Bool(true)
        {
            // Report both halves: a confirm failure on one side is usually caused
            // by the other, and one response alone does not say which.
            bail!("pair.confirm failed: listener {listener_confirm}, dialer {dialer_confirm}");
        }

        // Each store now admits the other, and only the other.
        assert_trusts(&mut listener_ctl, &self.dialer.node_id, deadline).await?;
        assert_trusts(&mut dialer_ctl, &self.listener.node_id, deadline).await?;

        Ok(format!(
            "both ends derived SAS {dialer_sas} and committed mutual trust"
        ))
    }

    /// Step 3 (negative): an unpaired sidecar is refused before any data flows.
    async fn step_allowlist(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;

        // Seed the intruder's own store with the listener so its local check
        // passes; the listener's accept-time allowlist is what must reject it.
        let mut store = TrustStore::load(&self.intruder.state_dir.join("trust.json"))?;
        store.add(&self.listener.node_id, "smoke", "listener", "smoke-seed")?;
        drop(store);
        self.intruder
            .start(&self.options.binary.clone(), deadline)
            .await?;

        // Watch the listener's events across the attempt. `hello` identifies this
        // connection as a control channel, which starts the event forwarding.
        let mut watch = Control::connect(&self.listener.socket, deadline).await?;
        watch.call("hello", "hello", json!({}), deadline).await?;

        // A sync consumer waits on the listener, so a sync stream that slipped past
        // the allowlist would show up as bytes on it.
        let mut sync_consumer = attach_stream(&self.listener.socket, SYNC_ALPN, deadline).await?;

        let (response, _socket) = open_tunnel(
            &self.intruder.socket,
            &self.listener.node_id,
            &self.listener_hint,
            deadline,
        )
        .await?;
        if response["ok"] != Value::Bool(false) {
            bail!("an unpaired peer's tunnel.open was not rejected: {response}");
        }
        let code = response["error"]["code"].as_str().unwrap_or_default();
        if code != "peer_not_allowed" {
            bail!("expected peer_not_allowed, got {code:?}: {response}");
        }

        if watch
            .saw_event("tunnel.accepted", NEGATIVE_EVENT_WINDOW)
            .await
        {
            bail!("the listener announced tunnel.accepted for an unpaired peer");
        }

        // The sync ALPN sits behind the same allowlist.
        let (response, _sync_socket) = open_tunnel_alpn(
            &self.intruder.socket,
            &self.listener.node_id,
            &self.listener_hint,
            Some(SYNC_ALPN),
            deadline,
        )
        .await?;
        if response["ok"] != Value::Bool(false) {
            bail!("an unpaired peer's sync tunnel.open was not rejected: {response}");
        }
        let code = response["error"]["code"].as_str().unwrap_or_default();
        if code != "peer_not_allowed" {
            bail!("expected peer_not_allowed on the sync ALPN, got {code:?}: {response}");
        }
        let mut byte = [0u8; 1];
        match tokio::time::timeout(NEGATIVE_EVENT_WINDOW, sync_consumer.read(&mut byte)).await {
            Err(_) => {}
            Ok(Ok(0)) => bail!("the listener closed a waiting sync consumer"),
            Ok(Ok(_)) => bail!("bytes reached the sync consumer from an unpaired peer"),
            Ok(Err(e)) => bail!("the waiting sync consumer failed: {e}"),
        }
        // Abandon the consumer. It must not swallow the sync stream step 8 opens.
        drop(sync_consumer);

        Ok(format!(
            "unpaired {} rejected with peer_not_allowed on the data and sync ALPNs, \
             no tunnel.accepted, and zero bytes to the sync consumer",
            short(&self.intruder.node_id)
        ))
    }

    /// Step 4: reach the test service's `/health` over the tunnel, byte for byte.
    async fn step_tunnel(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;
        let body = self
            .fetch_health(&self.dialer.socket.clone(), deadline)
            .await?;
        if body != HEALTH_BODY {
            bail!(
                "unexpected /health body: {:?}",
                String::from_utf8_lossy(&body)
            );
        }
        Ok(format!(
            "GET /health over the tunnel returned {} byte for byte",
            String::from_utf8_lossy(HEALTH_BODY)
        ))
    }

    /// Step 5: an SSE response crosses as separate frames, in order, incrementally.
    ///
    /// The proof is a lock-step exchange rather than a stopwatch: the test service
    /// emits one frame, then blocks reading one byte of the still-open request body
    /// before emitting the next. So the harness can only ever see frame N+1 if the
    /// tunnel delivered frame N to it, unbuffered, while the response was still in
    /// progress. A tunnel that buffered the response would deadlock both ends and
    /// surface as a frame-read timeout, not as a flaky timing margin on a loaded
    /// runner. It also proves the passthrough is full duplex, which SSE over a
    /// half-closed request would not.
    async fn step_streaming(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;
        let (response, socket) = open_tunnel(
            &self.dialer.socket,
            &self.listener.node_id,
            &self.listener_hint,
            deadline,
        )
        .await?;
        ok_result(response, "tunnel.open for the SSE request")?;

        let mut stream = socket;
        // No `Connection: close` here: the request body stays open to carry the
        // per-frame pulls the service waits on.
        stream
            .get_mut()
            .write_all(b"GET /stream HTTP/1.1\r\nHost: sotto-smoke\r\n\r\n")
            .await?;

        let started = Instant::now();
        let mut payloads: Vec<String> = Vec::new();
        for expected in STREAM_FRAMES {
            let payload = read_data_frame(&mut stream)
                .await
                .with_context(|| format!("waiting for SSE frame {expected:?}"))?;
            if payload != *expected {
                payloads.push(payload);
                bail!("SSE frames arrived out of order: {payloads:?}, expected {STREAM_FRAMES:?}");
            }
            payloads.push(payload);
            if expected != &STREAM_DONE {
                // Pull the next frame. The service is blocked on this byte, so it
                // could not have written ahead.
                stream.get_mut().write_all(b".").await?;
                stream.get_mut().flush().await?;
            }
        }

        Ok(format!(
            "{} data frames arrived one at a time, in order, over {:?}, terminated by {STREAM_DONE}",
            payloads.len(),
            started.elapsed()
        ))
    }

    /// Step 6 (opt-in): the pair completes a tunnel rendezvoused through a relay.
    async fn step_relay(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;
        let relay_url = self
            .options
            .relay_url
            .clone()
            .ok_or_else(|| anyhow!("no relay configured"))?;

        let config = self.work_dir.join("relay.toml");
        std::fs::write(
            &config,
            format!("[relay]\nmode = \"custom\"\nurl = \"{relay_url}\"\n"),
        )
        .context("writing the relay sidecar config")?;

        let mut listener = Node::new(
            "relay-listener",
            "listen",
            &self.work_dir,
            &config,
            Some(self.service),
        )?;
        let mut dialer = Node::new("relay-dialer", "dial", &self.work_dir, &config, None)?;
        let binary = self.options.binary.clone();
        listener.start(&binary, deadline).await?;
        dialer.start(&binary, deadline).await?;

        let mut listener_ctl = Control::connect(&listener.socket, deadline).await?;
        let mut dialer_ctl = Control::connect(&dialer.socket, deadline).await?;
        pair_over_control(&mut listener_ctl, &mut dialer_ctl, deadline).await?;

        // Rendezvous through the relay alone: no direct-address hints at all.
        let hint = json!({
            "node_id": listener.node_id,
            "relay_url": relay_url,
            "direct_addresses": [],
        });
        let (response, mut socket) =
            open_tunnel(&dialer.socket, &listener.node_id, &hint, deadline).await?;
        let result = ok_result(response, "tunnel.open over the relay")?;
        let direct = result["direct"].as_bool().unwrap_or(false);

        socket
            .get_mut()
            .write_all(http_get("/health").as_bytes())
            .await?;
        let body = read_http_body(&mut socket).await?;
        drop(socket);
        self.relay_nodes.push(listener);
        self.relay_nodes.push(dialer);

        if body != HEALTH_BODY {
            bail!(
                "relayed /health body mismatch: {:?}",
                String::from_utf8_lossy(&body)
            );
        }
        if self.options.require_relay_path && direct {
            bail!("--require-relay-path was set but the tunnel took a direct path");
        }

        Ok(format!(
            "relayed tunnel via {relay_url} reached /health (direct = {direct})"
        ))
    }

    /// Step 7: the path settles to direct (hole-punched) rather than relayed.
    async fn step_direct(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;
        let settle_by = Instant::now() + DIRECT_SETTLE;
        loop {
            let (response, socket) = open_tunnel(
                &self.dialer.socket,
                &self.listener.node_id,
                &self.listener_hint,
                deadline,
            )
            .await?;
            let result = ok_result(response, "tunnel.open for the direct-path check")?;
            // Drop the tunnel before the next attempt so no idle connection is
            // left registered on the listener.
            drop(socket);
            if result["direct"] == Value::Bool(true) {
                return Ok("the tunnel reported a direct (hole-punched) path".to_string());
            }
            if Instant::now() >= settle_by {
                bail!(
                    "no direct path within {DIRECT_SETTLE:?}; last tunnel.open reported {result}"
                );
            }
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    }

    /// Step 8: revoking a peer with a live tunnel tears it down and bars the next.
    async fn step_revocation(&mut self) -> Result<String> {
        let deadline = self.options.step_timeout;

        // A tunnel the test service deliberately holds open, so the revocation has
        // something live to tear down.
        let (response, mut held) = open_tunnel(
            &self.dialer.socket,
            &self.listener.node_id,
            &self.listener_hint,
            deadline,
        )
        .await?;
        ok_result(response, "tunnel.open for the held connection")?;
        held.get_mut()
            .write_all(http_get("/hold").as_bytes())
            .await?;
        let mut header = [0u8; 1];
        held.read_exact(&mut header)
            .await
            .context("the held tunnel never delivered any bytes")?;

        // A live sync stream, attached on the listener, with a frame each way.
        let mut consumer = attach_stream(&self.listener.socket, SYNC_ALPN, deadline).await?;
        let (response, mut phone) = open_tunnel_alpn(
            &self.dialer.socket,
            &self.listener.node_id,
            &self.listener_hint,
            Some(SYNC_ALPN),
            deadline,
        )
        .await?;
        ok_result(response, "tunnel.open on the sync ALPN")?;
        let hello = sync_frame(br#"{"type":"hello"}"#);
        phone.get_mut().write_all(&hello).await?;
        let attached = read_line_json(&mut consumer, deadline, "control.attach").await?;
        let attached = ok_result(attached, "control.attach on the sync ALPN")?;
        if attached["alpn"] != SYNC_ALPN || attached["node_id"] != self.dialer.node_id.as_str() {
            bail!("control.attach surfaced the wrong stream: {attached}");
        }
        expect_exact(&mut consumer, &hello, deadline, "the phone's sync frame").await?;
        let ack = sync_frame(br#"{"type":"hello_ack"}"#);
        consumer.get_mut().write_all(&ack).await?;
        expect_exact(&mut phone, &ack, deadline, "the Mac's sync frame").await?;

        let mut listener_ctl = Control::connect(&self.listener.socket, deadline).await?;
        let revoke = listener_ctl
            .call(
                "revoke",
                "trust.revoke",
                json!({"node_id": self.dialer.node_id}),
                deadline,
            )
            .await?;
        let torn_down = revoke["torn_down"].as_u64().unwrap_or(0);
        if torn_down < 2 {
            bail!(
                "trust.revoke reported torn_down = {torn_down} with a live tunnel and a \
                 live sync stream open"
            );
        }

        // The held tunnel must die rather than keep streaming.
        let mut drain = Vec::new();
        tokio::time::timeout(TEARDOWN_WINDOW, held.read_to_end(&mut drain))
            .await
            .map_err(|_| {
                anyhow!("the revoked peer's tunnel was still open after {TEARDOWN_WINDOW:?}")
            })?
            .ok();
        drop(held);
        let mut drain = Vec::new();
        tokio::time::timeout(TEARDOWN_WINDOW, consumer.read_to_end(&mut drain))
            .await
            .map_err(|_| {
                anyhow!("the revoked peer's sync stream was still open after {TEARDOWN_WINDOW:?}")
            })?
            .ok();
        if !drain.is_empty() {
            bail!("bytes reached the sync consumer after the revoke");
        }
        drop(consumer);
        drop(phone);

        // And the next dial is refused with the code that says why.
        let (retry, _socket) = open_tunnel(
            &self.dialer.socket,
            &self.listener.node_id,
            &self.listener_hint,
            deadline,
        )
        .await?;
        if retry["ok"] != Value::Bool(false) {
            bail!("a revoked peer's tunnel.open succeeded: {retry}");
        }
        let code = retry["error"]["code"].as_str().unwrap_or_default();
        if code != "peer_revoked" {
            bail!("expected peer_revoked after revocation, got {code:?}: {retry}");
        }
        let (retry, _socket) = open_tunnel_alpn(
            &self.dialer.socket,
            &self.listener.node_id,
            &self.listener_hint,
            Some(SYNC_ALPN),
            deadline,
        )
        .await?;
        let code = retry["error"]["code"].as_str().unwrap_or_default();
        if retry["ok"] != Value::Bool(false) || code != "peer_revoked" {
            bail!("expected peer_revoked on the sync ALPN after revocation: {retry}");
        }

        Ok(format!(
            "a sync frame crossed each way; trust.revoke tore down {torn_down} live \
             connection(s); the next dial on either ALPN returned peer_revoked"
        ))
    }

    /// `GET /health` over a fresh tunnel from `socket`, returning the body.
    async fn fetch_health(&self, socket: &Path, deadline: Duration) -> Result<Vec<u8>> {
        let (response, mut tunnel) = open_tunnel(
            socket,
            &self.listener.node_id,
            &self.listener_hint,
            deadline,
        )
        .await?;
        ok_result(response, "tunnel.open for the health request")?;
        tunnel
            .get_mut()
            .write_all(http_get("/health").as_bytes())
            .await?;
        read_http_body(&mut tunnel).await
    }

    /// Stop every sidecar process the run started.
    async fn shutdown(&mut self) {
        self.listener.stop().await;
        self.dialer.stop().await;
        self.intruder.stop().await;
        for node in &mut self.relay_nodes {
            node.stop().await;
        }
        let _ = &self.offline_config;
    }
}

/// One `sotto-sidecar` child process and the paths it was launched with.
struct Node {
    label: &'static str,
    role: &'static str,
    state_dir: PathBuf,
    socket: PathBuf,
    config: PathBuf,
    backend: Option<SocketAddr>,
    /// The UDP port the endpoint binds, also advertised as a loopback public
    /// address so a relay-disabled peer has a dialable hint (transport spec 6.4).
    bind_port: u16,
    /// The probe socket holding [`Node::bind_port`] until the child is spawned, so
    /// two nodes laid out back to back cannot be handed the same port.
    port_probe: Option<std::net::UdpSocket>,
    child: Option<Child>,
    node_id: String,
}

impl Node {
    /// Lay out one node's state directory and reserve its UDP port.
    fn new(
        label: &'static str,
        role: &'static str,
        work_dir: &Path,
        config: &Path,
        backend: Option<SocketAddr>,
    ) -> Result<Self> {
        let state_dir = work_dir.join(label);
        std::fs::create_dir_all(&state_dir)
            .with_context(|| format!("creating {}", state_dir.display()))?;
        let probe =
            std::net::UdpSocket::bind("0.0.0.0:0").context("probing for a free UDP port")?;
        let bind_port = probe.local_addr()?.port();
        Ok(Self {
            label,
            role,
            socket: work_dir.join(format!("{label}.sock")),
            state_dir,
            config: config.to_path_buf(),
            backend,
            bind_port,
            port_probe: Some(probe),
            child: None,
            node_id: String::new(),
        })
    }

    /// Launch the process and block until it reports its NodeId and its control
    /// socket is connectable.
    ///
    /// Returns:
    ///     The node's NodeId, lowercase hex.
    async fn start(&mut self, binary: &Path, deadline: Duration) -> Result<String> {
        if self.child.is_some() {
            return Ok(self.node_id.clone());
        }
        // Release the reserved port only now, so the child binds a port no sibling
        // node was handed while the topology was being laid out.
        self.port_probe.take();
        let mut command = Command::new(binary);
        command
            .arg(self.role)
            .arg("--socket")
            .arg(&self.socket)
            .arg("--state-dir")
            .arg(&self.state_dir)
            .arg("--config")
            .arg(&self.config)
            .arg("--bind-port")
            .arg(self.bind_port.to_string())
            .arg("--public-addrs")
            .arg(format!("127.0.0.1:{}", self.bind_port));
        if let Some(backend) = self.backend {
            command.arg("--backend").arg(backend.to_string());
        }
        // Every setting is passed explicitly, so an inherited SOTTO_* variable
        // must not override it (config-and-secrets.md section 4).
        for (key, _) in std::env::vars() {
            if key.starts_with("SOTTO_") {
                command.env_remove(key);
            }
        }
        command
            .env("RUST_LOG", "off")
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .kill_on_drop(true);

        let mut child = command
            .spawn()
            .with_context(|| format!("spawning {} {}", binary.display(), self.role))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| anyhow!("{} produced no stdout", self.label))?;
        self.child = Some(child);

        let node_id = tokio::time::timeout(deadline, read_node_id(stdout))
            .await
            .map_err(|_| anyhow!("{} did not report a node_id in time", self.label))??;
        wait_for_socket(&self.socket, deadline)
            .await
            .with_context(|| format!("{} control socket", self.label))?;
        self.node_id = node_id.clone();
        Ok(node_id)
    }

    /// Terminate the process if it is running and remove its control socket.
    async fn stop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
        let _ = std::fs::remove_file(&self.socket);
    }
}

/// Read the `node_id <hex>` line the sidecar prints once its endpoint binds.
async fn read_node_id(stdout: tokio::process::ChildStdout) -> Result<String> {
    let mut lines = BufReader::new(stdout).lines();
    while let Some(line) = lines.next_line().await? {
        if let Some(id) = line.trim().strip_prefix("node_id ") {
            return Ok(id.to_string());
        }
    }
    bail!("the sidecar exited before reporting a node_id")
}

/// Assert a node persisted its secret key at `0600` (transport spec 3.2, 10).
fn assert_persisted_key(state_dir: &Path) -> Result<()> {
    let key_file = state_dir.join("node.key");
    let meta = std::fs::metadata(&key_file)
        .with_context(|| format!("no persisted key at {}", key_file.display()))?;
    if meta.len() == 0 {
        bail!("the persisted key {} is empty", key_file.display());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = meta.permissions().mode() & 0o777;
        if mode != 0o600 {
            bail!(
                "the persisted key {} is mode {mode:o}, want 600",
                key_file.display()
            );
        }
    }
    Ok(())
}

/// The first eight hex characters of a NodeId, for readable report detail.
fn short(node_id: &str) -> String {
    node_id.chars().take(8).collect()
}

/// Build a dial hint that reaches a listener bound on all interfaces.
///
/// The CLI binds the endpoint on `0.0.0.0`, so `node.info` advertises
/// `0.0.0.0:<port>` (and IPv6 forms). Rewrite the wildcard IPv4 address to
/// loopback and drop IPv6, so a relay-disabled dial on one host reaches the
/// listener at `127.0.0.1`. Duplicates are collapsed.
///
/// Arguments:
///     node_id: The listener's NodeId.
///     advertised: The addresses from the listener's `node.info`.
///
/// Returns:
///     A `node_addr` value suitable as the `tunnel.open` hint.
fn loopback_hint(node_id: &str, advertised: &[String]) -> Value {
    let mut direct: Vec<String> = Vec::new();
    for address in advertised {
        let Ok(socket) = address.parse::<SocketAddr>() else {
            continue;
        };
        let SocketAddr::V4(v4) = socket else {
            // An IPv6 literal; loopback IPv4 is enough for a single-host run.
            continue;
        };
        let host = if v4.ip().is_unspecified() {
            "127.0.0.1".to_string()
        } else {
            v4.ip().to_string()
        };
        let entry = format!("{host}:{}", v4.port());
        if !direct.contains(&entry) {
            direct.push(entry);
        }
    }
    json!({"node_id": node_id, "relay_url": Value::Null, "direct_addresses": direct})
}

/// A minimal HTTP/1.1 request the loopback test service understands.
fn http_get(path: &str) -> String {
    format!("GET {path} HTTP/1.1\r\nHost: sotto-smoke\r\nConnection: close\r\n\r\n")
}

/// Unwrap a control response, returning its `result` or an error naming `what`.
fn ok_result(response: Value, what: &str) -> Result<Value> {
    if response["ok"] == Value::Bool(true) {
        return Ok(response["result"].clone());
    }
    bail!("{what} failed: {response}")
}

/// Assert a node's `trust.list` admits `peer` and has not revoked it.
async fn assert_trusts(control: &mut Control, peer: &str, deadline: Duration) -> Result<()> {
    let listed = control
        .call("trust", "trust.list", json!({}), deadline)
        .await?;
    let peers = listed["peers"]
        .as_array()
        .ok_or_else(|| anyhow!("trust.list returned no peers array: {listed}"))?;
    let found = peers.iter().any(|p| {
        p["node_id"] == Value::String(peer.to_string()) && p["revoked"] != Value::Bool(true)
    });
    if !found {
        bail!("trust store does not admit {}: {listed}", short(peer));
    }
    Ok(())
}

/// Drive a full pair.offer / pair.accept / pair.confirm handshake to mutual trust.
async fn pair_over_control(
    listener: &mut Control,
    dialer: &mut Control,
    deadline: Duration,
) -> Result<String> {
    let offer = listener
        .call(
            "offer",
            "pair.offer",
            json!({"label": "smoke-dialer"}),
            deadline,
        )
        .await?;
    let accept = dialer
        .call(
            "accept",
            "pair.accept",
            json!({"ticket": offer["ticket"], "label": "smoke-listener"}),
            deadline,
        )
        .await?;
    let sas = accept["sas"]
        .as_str()
        .ok_or_else(|| anyhow!("pair.accept returned no SAS: {accept}"))?
        .to_string();
    let listener_event = listener.event("pairing.sas", deadline).await?;
    dialer.event("pairing.sas", deadline).await?;
    if listener_event["data"]["digits"] != Value::String(sas.clone()) {
        bail!("SAS digits differ across the two ends");
    }

    let confirm = json!({"id": "confirm", "method": "pair.confirm", "params": {"match": true}});
    listener.send(&confirm).await?;
    dialer.send(&confirm).await?;
    ok_result(listener.response("confirm", deadline).await?, "confirm")?;
    ok_result(dialer.response("confirm", deadline).await?, "confirm")?;
    Ok(sas)
}

/// A client of one sidecar's NDJSON control socket.
///
/// Server-to-client events share the socket with responses, so an event read
/// while waiting for a response is buffered rather than dropped: the pairing SAS
/// event routinely arrives before the `pair.accept` response it belongs to.
struct Control {
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    writer: tokio::net::unix::OwnedWriteHalf,
    pending: VecDeque<Value>,
}

impl Control {
    /// Connect to a control socket, retrying while the server binds it.
    async fn connect(path: &Path, deadline: Duration) -> Result<Self> {
        wait_for_socket(path, deadline).await?;
        let stream = UnixStream::connect(path)
            .await
            .with_context(|| format!("connecting to {}", path.display()))?;
        let (reader, writer) = stream.into_split();
        Ok(Self {
            reader: BufReader::new(reader),
            writer,
            pending: VecDeque::new(),
        })
    }

    /// Send one control request.
    async fn send(&mut self, request: &Value) -> Result<()> {
        let mut line = request.to_string();
        line.push('\n');
        self.writer.write_all(line.as_bytes()).await?;
        self.writer.flush().await?;
        Ok(())
    }

    /// Read one JSON line (a response or an event) within the deadline.
    async fn next_message(&mut self, deadline: Duration) -> Result<Value> {
        let mut line = String::new();
        let read = tokio::time::timeout(deadline, self.reader.read_line(&mut line))
            .await
            .map_err(|_| anyhow!("the control socket went quiet for {deadline:?}"))??;
        if read == 0 {
            bail!("the control socket closed unexpectedly");
        }
        serde_json::from_str(line.trim_end())
            .with_context(|| format!("parsing control line {line:?}"))
    }

    /// Read until the response with `id` arrives, buffering any events seen.
    async fn response(&mut self, id: &str, deadline: Duration) -> Result<Value> {
        if let Some(index) = self.pending.iter().position(|v| v["id"] == id) {
            return Ok(self.pending.remove(index).expect("index is in range"));
        }
        loop {
            let message = self.next_message(deadline).await?;
            if message["id"] == id {
                return Ok(message);
            }
            self.pending.push_back(message);
        }
    }

    /// Read until the named event arrives, buffering any responses seen.
    async fn event(&mut self, name: &str, deadline: Duration) -> Result<Value> {
        if let Some(index) = self.pending.iter().position(|v| v["event"] == name) {
            return Ok(self.pending.remove(index).expect("index is in range"));
        }
        loop {
            let message = self.next_message(deadline).await?;
            if message["event"] == name {
                return Ok(message);
            }
            self.pending.push_back(message);
        }
    }

    /// Whether the named event arrives within `window`. Used for the negative
    /// assertion in step 3, so a timeout is the expected (good) outcome.
    async fn saw_event(&mut self, name: &str, window: Duration) -> bool {
        if self.pending.iter().any(|v| v["event"] == name) {
            return true;
        }
        tokio::time::timeout(window, async {
            loop {
                match self.next_message(window).await {
                    Ok(message) => {
                        if message["event"] == name {
                            return true;
                        }
                    }
                    Err(_) => return false,
                }
            }
        })
        .await
        .unwrap_or(false)
    }

    /// Send a request and return its `result`, erroring on a non-`ok` response.
    async fn call(
        &mut self,
        id: &str,
        method: &str,
        params: Value,
        deadline: Duration,
    ) -> Result<Value> {
        self.send(&json!({"id": id, "method": method, "params": params}))
            .await?;
        let response = self.response(id, deadline).await?;
        ok_result(response, method)
    }
}

/// Open a data tunnel over a sidecar's control socket and return the `tunnel.open`
/// response plus the (now raw passthrough) socket.
///
/// The response is returned unwrapped so a caller can assert on a rejection code;
/// on rejection the returned socket carries no tunnel.
async fn open_tunnel(
    socket: &Path,
    peer: &str,
    hint: &Value,
    deadline: Duration,
) -> Result<(Value, BufReader<UnixStream>)> {
    open_tunnel_alpn(socket, peer, hint, None, deadline).await
}

/// [`open_tunnel`] with an explicit ALPN (transport spec 8.3), the way the phone
/// opens a sync stream. `None` uses the dialer's configured data ALPN.
async fn open_tunnel_alpn(
    socket: &Path,
    peer: &str,
    hint: &Value,
    alpn: Option<&str>,
    deadline: Duration,
) -> Result<(Value, BufReader<UnixStream>)> {
    wait_for_socket(socket, deadline).await?;
    let mut stream = UnixStream::connect(socket)
        .await
        .with_context(|| format!("connecting to {}", socket.display()))?;
    let mut params = json!({"node_id": peer, "node_addr": hint});
    if let Some(alpn) = alpn {
        params["alpn"] = json!(alpn);
    }
    let mut request =
        json!({"id": "tunnel", "method": "tunnel.open", "params": params}).to_string();
    request.push('\n');
    stream.write_all(request.as_bytes()).await?;

    let mut reader = BufReader::new(stream);
    let response = read_line_json(&mut reader, deadline, "tunnel.open").await?;
    Ok((response, reader))
}

/// Send `control.attach` for `alpn` on the listener's socket and return the
/// socket. The answer arrives only once a matching peer stream is surfaced, so the
/// caller reads it with [`read_line_json`] when it expects one.
async fn attach_stream(
    socket: &Path,
    alpn: &str,
    deadline: Duration,
) -> Result<BufReader<UnixStream>> {
    wait_for_socket(socket, deadline).await?;
    let mut stream = UnixStream::connect(socket)
        .await
        .with_context(|| format!("connecting to {}", socket.display()))?;
    let mut request =
        json!({"id": "attach", "method": "control.attach", "params": {"alpn": alpn}}).to_string();
    request.push('\n');
    stream.write_all(request.as_bytes()).await?;
    Ok(BufReader::new(stream))
}

/// Read one NDJSON response line within `deadline`.
async fn read_line_json(
    reader: &mut BufReader<UnixStream>,
    deadline: Duration,
    what: &str,
) -> Result<Value> {
    let mut line = String::new();
    let read = tokio::time::timeout(deadline, reader.read_line(&mut line))
        .await
        .map_err(|_| anyhow!("{what} did not answer within {deadline:?}"))??;
    if read == 0 {
        bail!("the control socket closed before answering {what}");
    }
    serde_json::from_str(line.trim_end())
        .with_context(|| format!("parsing {what} response {line:?}"))
}

/// Frame `body` the way the sync endpoints do (sync.md 2.1): a 4-byte big-endian
/// length, then the body. The sidecar relays it opaquely.
fn sync_frame(body: &[u8]) -> Vec<u8> {
    let mut out = (body.len() as u32).to_be_bytes().to_vec();
    out.extend_from_slice(body);
    out
}

/// Read exactly `expected.len()` bytes within `deadline` and require a match.
async fn expect_exact(
    reader: &mut BufReader<UnixStream>,
    expected: &[u8],
    deadline: Duration,
    what: &str,
) -> Result<()> {
    let mut got = vec![0u8; expected.len()];
    tokio::time::timeout(deadline, reader.read_exact(&mut got))
        .await
        .map_err(|_| anyhow!("{what} did not arrive within {deadline:?}"))?
        .with_context(|| format!("reading {what}"))?;
    if got != expected {
        bail!("{what} arrived altered: {got:?}");
    }
    Ok(())
}

/// Read lines until the next SSE `data:` frame and return its payload.
///
/// Bounded by [`STREAM_FRAME_TIMEOUT`], so a tunnel that buffers the response
/// (leaving the lock-step exchange deadlocked) fails by name rather than sitting
/// on the step deadline.
async fn read_data_frame<R>(stream: &mut R) -> Result<String>
where
    R: tokio::io::AsyncBufRead + Unpin,
{
    tokio::time::timeout(STREAM_FRAME_TIMEOUT, async {
        let mut line = String::new();
        loop {
            line.clear();
            if stream.read_line(&mut line).await? == 0 {
                bail!("the stream ended before the next data frame");
            }
            if let Some(payload) = line.trim_end().strip_prefix("data: ") {
                return Ok(payload.to_string());
            }
        }
    })
    .await
    .map_err(|_| {
        anyhow!(
            "no data frame within {STREAM_FRAME_TIMEOUT:?}: the tunnel buffered the \
             response instead of passing it through"
        )
    })?
}

/// Read an HTTP response to EOF and return its body.
async fn read_http_body(stream: &mut BufReader<UnixStream>) -> Result<Vec<u8>> {
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).await?;
    let split = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or_else(|| anyhow!("no HTTP header terminator in {} bytes", raw.len()))?;
    Ok(raw[split + 4..].to_vec())
}

/// Wait until a Unix socket path exists and accepts a connection.
async fn wait_for_socket(path: &Path, deadline: Duration) -> Result<()> {
    let until = Instant::now() + deadline;
    loop {
        if UnixStream::connect(path).await.is_ok() {
            return Ok(());
        }
        if Instant::now() >= until {
            bail!("{} never became connectable", path.display());
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

/// Start the loopback test service the listener bridges to and return its address.
///
/// Three routes, each the minimum that makes a smoke step meaningful:
/// `/health` answers a fixed JSON body, `/stream` emits SSE frames spaced in time,
/// and `/hold` answers and then keeps the connection open so a revocation has a
/// live tunnel to tear down.
async fn start_test_service() -> Result<SocketAddr> {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .context("binding the smoke test service")?;
    let addr = listener.local_addr()?;
    tokio::spawn(async move {
        while let Ok((socket, _)) = listener.accept().await {
            tokio::spawn(async move {
                if let Err(e) = serve_test_request(socket).await {
                    tracing::debug!(error = %e, "smoke test service connection ended");
                }
            });
        }
    });
    Ok(addr)
}

/// Serve one request on the loopback test service.
async fn serve_test_request(socket: tokio::net::TcpStream) -> Result<()> {
    let mut stream = BufReader::new(socket);
    let mut request_line = String::new();
    stream.read_line(&mut request_line).await?;
    // Drain the rest of the request head so the client is not left blocked on a
    // full send buffer while we reply.
    loop {
        let mut header = String::new();
        if stream.read_line(&mut header).await? == 0 || header.trim().is_empty() {
            break;
        }
    }
    let path = request_line.split_whitespace().nth(1).unwrap_or("/");

    match path {
        "/health" => {
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\
                 Connection: close\r\n\r\n",
                HEALTH_BODY.len()
            );
            stream.get_mut().write_all(head.as_bytes()).await?;
            stream.get_mut().write_all(HEALTH_BODY).await?;
        }
        "/stream" => {
            let head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\
                        Cache-Control: no-cache\r\n\r\n";
            stream.get_mut().write_all(head.as_bytes()).await?;
            stream.get_mut().flush().await?;
            // Lock step: emit one frame, then block on one byte of the still-open
            // request body before emitting the next. The client cannot see frame
            // N+1 unless frame N reached it while the response was in flight, which
            // is what makes step 5 a proof rather than a stopwatch.
            for (index, payload) in STREAM_FRAMES.iter().enumerate() {
                stream
                    .get_mut()
                    .write_all(format!("data: {payload}\n\n").as_bytes())
                    .await?;
                stream.get_mut().flush().await?;
                if index + 1 < STREAM_FRAMES.len() {
                    let mut pull = [0u8; 1];
                    stream.read_exact(&mut pull).await?;
                }
            }
        }
        "/hold" => {
            let head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\
                        Connection: close\r\n\r\n";
            stream.get_mut().write_all(head.as_bytes()).await?;
            stream.get_mut().write_all(b"data: holding\n\n").await?;
            stream.get_mut().flush().await?;
            // Hold until the peer goes away; the revocation teardown is what ends
            // this, and the read resolves as soon as the connection dies.
            let mut sink = Vec::new();
            let _ = stream.read_to_end(&mut sink).await;
            return Ok(());
        }
        _ => {
            stream
                .get_mut()
                .write_all(
                    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                )
                .await?;
        }
    }
    stream.get_mut().flush().await?;
    stream.get_mut().shutdown().await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wildcard_addresses_are_rewritten_to_loopback() {
        let hint = loopback_hint(
            "ab12",
            &[
                "0.0.0.0:41234".to_string(),
                "[::]:41234".to_string(),
                "192.168.1.7:41234".to_string(),
                "0.0.0.0:41234".to_string(),
                "not-an-address".to_string(),
            ],
        );
        assert_eq!(hint["node_id"], "ab12");
        assert_eq!(
            hint["direct_addresses"],
            json!(["127.0.0.1:41234", "192.168.1.7:41234"])
        );
    }

    #[test]
    fn a_report_with_only_skips_and_xfails_is_green() {
        let report = SmokeReport {
            steps: vec![
                outcome(1, StepStatus::Pass),
                outcome(6, StepStatus::Skip),
                outcome(7, StepStatus::Xfail),
            ],
        };
        assert!(report.ok());
        assert!(report.render().contains("gate: PASS"));
        let parsed: Value = serde_json::from_str(&report.to_json()).unwrap();
        assert_eq!(parsed["ok"], true);
        assert_eq!(parsed["steps"][1]["status"], "skip");
    }

    #[test]
    fn any_failed_step_turns_the_gate_red() {
        let report = SmokeReport {
            steps: vec![outcome(1, StepStatus::Pass), outcome(4, StepStatus::Fail)],
        };
        assert!(!report.ok());
        assert!(report.render().contains("gate: FAIL"));
        assert_eq!(report.step(4).unwrap().status, StepStatus::Fail);
        assert!(report.step(9).is_none());
    }

    #[test]
    fn the_required_set_is_the_spec_9_2_set() {
        assert_eq!(REQUIRED_STEPS, &[1, 2, 3, 4, 5, 8]);
        assert!(!REQUIRED_STEPS.contains(&6), "relay fallback needs a relay");
        assert!(
            !REQUIRED_STEPS.contains(&7),
            "direct upgrade is xfail-allowed"
        );
    }

    /// Step 5's proof rests on the test service withholding the next frame until
    /// it is pulled. If the service ever wrote the whole response ahead, the step
    /// would pass against a fully buffering tunnel, so assert the lock step
    /// directly, over plain TCP, with no sidecar in the path.
    #[tokio::test]
    async fn the_stream_service_withholds_the_next_frame_until_pulled() {
        let addr = start_test_service().await.expect("test service binds");
        let socket = tokio::net::TcpStream::connect(addr)
            .await
            .expect("test service accepts");
        let mut stream = BufReader::new(socket);
        stream
            .get_mut()
            .write_all(b"GET /stream HTTP/1.1\r\nHost: sotto-smoke\r\n\r\n")
            .await
            .expect("request is written");

        assert_eq!(
            read_data_frame(&mut stream).await.expect("first frame"),
            STREAM_FRAMES[0]
        );

        // Consume the frame's blank terminator line, which was written with it.
        let mut line = String::new();
        stream.read_line(&mut line).await.expect("frame terminator");
        assert_eq!(line, "\n");

        // Unpulled, nothing more arrives.
        line.clear();
        let early = tokio::time::timeout(Duration::from_millis(300), stream.read_line(&mut line))
            .await
            .is_ok();
        assert!(
            !early,
            "the service wrote ahead of the pull, which would let a buffering \
             tunnel pass step 5: got {line:?}"
        );

        // Pulled, the next frame arrives.
        stream.get_mut().write_all(b".").await.expect("pull byte");
        assert_eq!(
            read_data_frame(&mut stream).await.expect("second frame"),
            STREAM_FRAMES[1]
        );
    }

    /// The service answers `/health` with exactly the body step 4 compares against.
    #[tokio::test]
    async fn the_health_route_answers_the_asserted_body() {
        let addr = start_test_service().await.expect("test service binds");
        let socket = tokio::net::TcpStream::connect(addr)
            .await
            .expect("test service accepts");
        let mut stream = BufReader::new(socket);
        stream
            .get_mut()
            .write_all(http_get("/health").as_bytes())
            .await
            .expect("request is written");
        let mut raw = Vec::new();
        stream.read_to_end(&mut raw).await.expect("response reads");
        assert!(
            raw.ends_with(HEALTH_BODY),
            "unexpected /health response: {:?}",
            String::from_utf8_lossy(&raw)
        );
    }

    #[test]
    fn every_step_number_has_a_name() {
        for number in 1..=8u8 {
            assert_ne!(step_name(number), "unknown", "step {number}");
        }
    }

    fn outcome(number: u8, status: StepStatus) -> StepOutcome {
        StepOutcome {
            number,
            name: step_name(number),
            status,
            detail: String::new(),
            required: REQUIRED_STEPS.contains(&number),
        }
    }
}
