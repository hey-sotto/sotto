// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

//! The sidecar's iroh endpoint: identity, listening, dialing, and the data-plane
//! bridge.
//!
//! The listener enforces the NodeId allowlist on every inbound connection before
//! any data flows (transport spec 5.2) and bridges accepted tunnels to a backend
//! TCP service (the orchestrator's loopback HTTP server). The dialer opens a
//! tunnel to a trusted peer by NodeId. The data plane is opaque bytes with one
//! exception: on an accepted tunnel the sidecar stamps the authenticated peer's
//! EndpointId onto the forwarded HTTP request head as `X-Sotto-Peer`, so the
//! orchestrator's fail-closed peer check is satisfied by the trust boundary
//! rather than the client (transport spec 5.2, and issue #375).

use std::net::{IpAddr, SocketAddr};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use data_encoding::HEXLOWER;
use iroh::endpoint::{
    presets, ConnectError, ConnectingError, Connection, ConnectionError, Incoming, RecvStream,
    SendStream, VarInt,
};
use iroh::{Endpoint, EndpointAddr, RelayMode as IrohRelayMode, RelayUrl, Watcher};
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::{broadcast, mpsc, oneshot, Mutex};
use tracing::{debug, warn};

use crate::config::{Config, RelayMode};
use crate::error::{Code, ControlError};
use crate::identity::{node_id_hex, parse_node_id_hex};
use crate::pair::{
    self, ack, gate, sas_digits, signal, Ticket, DEFAULT_WINDOW_S, NONCE_LEN, PAIR_METHOD,
};
use crate::protocol::{event_line, NodeAddrWire, NodeInfoResult, StatusResult};
use crate::routing::{route_alpn, AlpnRoute, AppStreamKind};
use crate::trust::TrustStore;
use crate::{CTRL_ALPN, PAIR_ALPN, SYNC_ALPN};

/// How long a finished tunnel waits for the peer to close the connection before
/// giving up and dropping it. Used by both the listener and the dialer so neither
/// side truncates finished-stream data the other has not yet read.
pub(crate) const GRACEFUL_CLOSE: Duration = Duration::from_secs(5);

/// How long a pairing exchange waits for the peer to finish its side before
/// tearing the connection down, so neither end truncates the other's decision.
const PAIR_DRAIN: Duration = Duration::from_secs(5);

/// Longest the offer driver waits on a single delivered connection's stream setup
/// and nonce, capped at the offer's remaining life. A legitimate dialer opens its
/// stream and presents the nonce in milliseconds, so a connection that stalls
/// past this is closed and the offer re-armed rather than letting it hold the
/// one-shot slot for the rest of the window (transport spec 4.4).
const PAIR_STREAM_DEADLINE: Duration = Duration::from_secs(5);

/// QUIC application close code for a peer that is not on the allowlist.
const CLOSE_PEER_NOT_ALLOWED: u32 = 1;
/// QUIC application close code for a peer whose trust was revoked.
const CLOSE_PEER_REVOKED: u32 = 2;
/// QUIC application close code for a pairing dial with no open offer to accept it.
const CLOSE_NO_OFFER: u32 = 3;
/// QUIC application close code for a connection whose ALPN no route serves. The
/// endpoint only negotiates the ALPNs it advertises, so this is defense in depth:
/// a protocol added to the advertised list without a route is closed rather than
/// falling through to the HTTP data bridge.
const CLOSE_UNKNOWN_ALPN: u32 = 4;

/// One accepted-stream queue: the listener produces into `tx`; the consumer takes
/// `rx` once, either in process ([`Sidecar::take_app_streams`]) or through the
/// local socket's `control.attach`, which parks it in `attach_rx`.
struct AppStreamQueue {
    tx: mpsc::Sender<ControlStream>,
    /// Taken once by the consumer. Behind a plain mutex so the take is a cheap
    /// non-async operation.
    rx: std::sync::Mutex<Option<mpsc::Receiver<ControlStream>>>,
    /// The receiver held for the `control.attach` path, filled from `rx` on first
    /// attach. Behind an async mutex so successive attaches `recv().await` the next
    /// accepted stream in turn without ever double-taking the receiver.
    attach_rx: Mutex<Option<mpsc::Receiver<ControlStream>>>,
}

impl AppStreamQueue {
    fn new() -> Self {
        let (tx, rx) = mpsc::channel(64);
        Self {
            tx,
            rx: std::sync::Mutex::new(Some(rx)),
            attach_rx: Mutex::new(None),
        }
    }
}

/// The role a sidecar instance plays.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    /// Home node: binds, accepts authenticated connections, bridges to the backend.
    Listen,
    /// Client node: dials a trusted peer by NodeId.
    Dial,
}

impl Role {
    /// The wire string used in `hello`.
    pub fn as_str(self) -> &'static str {
        match self {
            Role::Listen => "listen",
            Role::Dial => "dial",
        }
    }
}

/// An inbound pairing connection handed from the accept loop to the offer driver.
struct PairConn {
    conn: Connection,
    /// The nonce the open offer expects this connection to present.
    expected_nonce: [u8; NONCE_LEN],
}

/// The outcome of a pairing exchange, delivered to the pending `pair.confirm`.
enum PairOutcome {
    /// Both sides confirmed; the peer's NodeId was committed to the trust store.
    Trusted(String),
    /// One side rejected or cancelled; nothing was added to either store.
    Mismatch,
}

/// The single active pairing session. Pairing is one-at-a-time (transport spec
/// error `already_pairing`), so at most one of these exists.
enum Pairing {
    /// A dialer has reserved the slot and is dialing the offerer, but the pairing
    /// connection is not yet established. Reserving up front makes concurrent
    /// `pair.accept` calls fail with `already_pairing` instead of racing.
    Dialing,
    /// An offer is open and awaiting its one inbound pairing connection. The
    /// accept loop hands the connection to the driver through `deliver`.
    Offered {
        nonce: [u8; NONCE_LEN],
        expires_at: i64,
        deliver: oneshot::Sender<PairConn>,
    },
    /// A pairing connection is established and the SAS is derived; the session is
    /// waiting for the local human's confirm decision.
    Confirming {
        /// Send the local decision (true = match) to the exchange driver.
        confirm: oneshot::Sender<bool>,
        /// Await the exchange driver's final outcome.
        outcome: oneshot::Receiver<PairOutcome>,
    },
}

/// The active pairing session tagged with a monotonic generation, so a timer or
/// driver started for one session never disturbs a later one that reused the slot.
struct PairingSlot {
    gen: u64,
    state: Pairing,
}

/// A live inbound data connection, tracked so `trust.revoke` can tear it down.
struct LiveConn {
    id: u64,
    node_id: String,
    conn: Connection,
}

/// Removes a [`LiveConn`] from the registry when the bridge task ends, whether it
/// returns normally, errors, or is cancelled.
///
/// `pub(crate)` so [`ControlStream::into_raw`] can hand it out for an in-crate
/// opaque passthrough without tripping the `private_interfaces` lint; the fields
/// stay private.
pub(crate) struct LiveGuard {
    id: u64,
    live: Arc<std::sync::Mutex<Vec<LiveConn>>>,
}

impl Drop for LiveGuard {
    fn drop(&mut self) {
        if let Ok(mut live) = self.live.lock() {
            live.retain(|c| c.id != self.id);
        }
    }
}

/// An open data tunnel: the QUIC connection plus its bidirectional stream.
///
/// The [`Connection`] is held so the stream stays alive for the tunnel's life.
pub struct Tunnel {
    conn: Connection,
    send: SendStream,
    recv: RecvStream,
    /// Whether the path is direct (hole-punched) rather than relayed.
    pub direct: bool,
    /// The relay URL in use, if any.
    pub relay_url: Option<String>,
}

impl Tunnel {
    /// Consume the tunnel into its connection guard and stream halves.
    ///
    /// The returned [`Connection`] must be kept alive for the streams' lifetime.
    pub fn into_stream(self) -> (Connection, SendStream, RecvStream) {
        (self.conn, self.send, self.recv)
    }
}

/// An open app-level message stream to a peer: the QUIC connection plus its
/// bidirectional stream. It carries either the app-control plane (tools.md
/// section 3, framed length-prefixed by [`crate::appctrl`]) or the replication
/// plane (sync.md section 2.1); [`ControlStream::kind`] says which.
///
/// The sidecar relays frames opaquely, so an unknown future message `type` still
/// crosses the link; callers that speak the control protocol (de)serialize frames
/// with [`crate::appctrl::encode`] / [`crate::appctrl::decode`]. The
/// [`ControlStream::send_frame`] / [`ControlStream::recv_frame`] helpers use the
/// control plane's 1 MiB framing and are not for a sync stream, whose endpoints
/// frame their own messages (8 MiB maximum).
///
/// Dropping the stream drops the [`Connection`], which closes it. A graceful
/// mutual teardown that guarantees a final frame is drained before the close is a
/// consumer concern (both ends must finish their send halves), handled by the
/// wiring that connects this stream to the orchestrator's local socket.
pub struct ControlStream {
    /// Held so the connection (and thus the stream) stays alive for the control
    /// stream's life; dropped with the struct, which closes the connection.
    _conn: Connection,
    send: SendStream,
    recv: RecvStream,
    /// Whether the path is direct (hole-punched) rather than relayed.
    pub direct: bool,
    peer_node_id: String,
    /// Which app-level plane this stream belongs to.
    kind: AppStreamKind,
    /// Keeps the connection registered for revocation teardown until the stream is
    /// dropped. `None` on a dialer-held stream: as with a data-plane tunnel, only the
    /// listener tracks live connections for revocation teardown; the dialer closes its
    /// own connection when it revokes a peer.
    _live: Option<LiveGuard>,
}

impl ControlStream {
    /// The verified NodeId of the peer on the far end, lowercase hex. On the
    /// listener this is the authorization identity every frame inherits (tools.md
    /// section 3.1).
    pub fn peer_node_id(&self) -> &str {
        &self.peer_node_id
    }

    /// Which app-level plane this stream belongs to (its ALPN).
    pub fn kind(&self) -> AppStreamKind {
        self.kind
    }

    /// Send one length-prefixed control frame to the peer.
    pub async fn send_frame(&mut self, payload: &[u8]) -> std::io::Result<()> {
        crate::appctrl::write_frame(&mut self.send, payload).await
    }

    /// Receive the next control frame from the peer, or `None` at end of stream.
    ///
    /// The framing layer imposes no read timeout, so a consumer that needs the
    /// section-3.8 tool timeouts wraps this call itself.
    pub async fn recv_frame(&mut self) -> std::io::Result<Option<Vec<u8>>> {
        crate::appctrl::read_frame(&mut self.recv).await
    }

    /// Consume the control stream into its connection guard, revocation guard, and
    /// raw stream halves, mirroring [`Tunnel::into_stream`].
    ///
    /// The returned [`Connection`] must be kept alive for the streams' lifetime,
    /// and the [`LiveGuard`] (present on a listener-held stream) must be held for
    /// the whole relay so `trust.revoke` can still tear the connection down
    /// (transport spec 5.3).
    ///
    /// The halves are for OPAQUE byte passthrough only: the local endpoints (the
    /// phone client and the orchestrator) already length-prefix-frame at their own
    /// sockets, so bytes must be copied verbatim and MUST NOT be re-framed through
    /// [`ControlStream::send_frame`] / [`ControlStream::recv_frame`], which would
    /// add a second length prefix and desync both endpoints.
    pub(crate) fn into_raw(self) -> (Connection, Option<LiveGuard>, SendStream, RecvStream) {
        (self._conn, self._live, self.send, self.recv)
    }
}

/// RAII counter for the active-tunnel gauge: increments on creation and
/// decrements on drop, so the count is correct even if a bridge task is
/// cancelled rather than returning normally.
pub struct TunnelGuard(Arc<AtomicUsize>);

impl TunnelGuard {
    fn new(counter: &Arc<AtomicUsize>) -> Self {
        counter.fetch_add(1, Ordering::SeqCst);
        Self(Arc::clone(counter))
    }
}

impl Drop for TunnelGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

/// Consecutive failed dials that make the dialer rebuild its iroh endpoint.
///
/// A failed dial costs up to `dial_timeout_ms` plus the Kotlin backoff (2 s to 60 s),
/// so 4 failures is roughly a minute of a healthy-looking link that never connects:
/// long enough that a transient radio blip or a Mac restart (which heals within one
/// or two retries) never triggers a rebuild, short enough that a wedged endpoint is
/// replaced within minutes instead of the 18 hours seen in issue #68.
pub const REDIAL_FAILURE_THRESHOLD: u32 = 4;

/// Minimum time between two endpoint rebuilds. An offline Mac fails every dial
/// forever; this caps the cost at one rebuild (a socket bind and relay reconnect)
/// every five minutes instead of one per threshold.
pub const REDIAL_MIN_INTERVAL: Duration = Duration::from_secs(300);

/// When the dialer rebuilds its endpoint after failed dials.
#[derive(Debug, Clone, Copy)]
pub struct RedialPolicy {
    /// Consecutive failed dials that trigger a rebuild.
    pub threshold: u32,
    /// Minimum time since the previous rebuild for the next one (the first is free).
    pub min_interval: Duration,
}

impl Default for RedialPolicy {
    fn default() -> Self {
        Self {
            threshold: REDIAL_FAILURE_THRESHOLD,
            min_interval: REDIAL_MIN_INTERVAL,
        }
    }
}

/// Failed-dial bookkeeping behind the dialer's endpoint self-heal.
#[derive(Debug, Default)]
struct RedialState {
    policy: RedialPolicy,
    /// Consecutive failed dials since the last success or rebuild.
    failures: u32,
    /// How many times the endpoint has been replaced.
    generation: u64,
    /// When the endpoint was last rebuilt; `None` until the first rebuild.
    last_built: Option<std::time::Instant>,
}

/// Bind a fresh iroh endpoint for `secret_key` and `config`.
///
/// Advertise the data, pairing, app-control, and sync ALPNs. The listener
/// accepts pairing connections while an offer is open, and gates every
/// inbound data, control, or sync connection by the NodeId allowlist before
/// any bytes flow (transport spec 4.4, 5.2; tools.md section 3.1). Every
/// advertised ALPN has a route in `handle_incoming`; anything else is closed.
async fn bind_endpoint(
    secret_key: &iroh::SecretKey,
    config: &Config,
    bind_addr: Option<SocketAddr>,
    alpn: &[u8],
) -> anyhow::Result<Endpoint> {
    let relay_mode = match config.relay.mode {
        RelayMode::Default => IrohRelayMode::Default,
        RelayMode::Disabled => IrohRelayMode::Disabled,
        RelayMode::Custom => {
            let url = config
                .relay
                .url
                .as_deref()
                .ok_or_else(|| anyhow::anyhow!("relay.url required for custom relay"))?;
            let url: RelayUrl = url.parse().map_err(|e| anyhow::anyhow!("relay.url: {e}"))?;
            IrohRelayMode::custom([url])
        }
    };
    let mut builder = Endpoint::builder(presets::Minimal)
        .secret_key(secret_key.clone())
        .alpns(vec![
            alpn.to_vec(),
            PAIR_ALPN.to_vec(),
            CTRL_ALPN.to_vec(),
            SYNC_ALPN.to_vec(),
        ])
        .relay_mode(relay_mode);
    if let Some(addr) = bind_addr {
        builder = builder
            .bind_addr(addr)
            .map_err(|e| anyhow::anyhow!("bind addr: {e}"))?;
    }
    builder.bind().await.map_err(|e| anyhow::anyhow!("{e}"))
}

/// The running sidecar endpoint and its shared state.
pub struct Sidecar {
    /// The live iroh endpoint. Swapped by [`Sidecar::rebuild_endpoint`] on the
    /// dialer; every user takes a cheap clone through [`Sidecar::endpoint`] and
    /// never holds the lock across an await.
    endpoint: std::sync::RwLock<Endpoint>,
    /// Inputs to rebuild the endpoint with the same identity and configuration.
    secret_key: iroh::SecretKey,
    bind_addr: Option<SocketAddr>,
    /// Failed-dial bookkeeping for the dialer's self-heal.
    redial: std::sync::Mutex<RedialState>,
    role: Role,
    trust: Arc<Mutex<TrustStore>>,
    config: Config,
    backend_addr: SocketAddr,
    /// ALPN both peers must match for the data plane (transport spec 10). Stored
    /// so the dialer reuses exactly the bytes the listener advertised.
    alpn: Vec<u8>,
    /// Stable public addresses advertised alongside discovered local ones for the
    /// directly-reachable posture (transport spec 6.4). Empty in the default
    /// outbound-only posture.
    public_addrs: Vec<SocketAddr>,
    events: broadcast::Sender<String>,
    active_tunnels: Arc<AtomicUsize>,
    /// Live inbound data connections, for revocation teardown (transport spec
    /// 5.3). A synchronous mutex so the [`LiveGuard`] can clean up on drop.
    live: Arc<std::sync::Mutex<Vec<LiveConn>>>,
    /// Monotonic id source for [`LiveConn`] entries.
    next_live_id: AtomicU64,
    /// The single active pairing session, if any (transport spec section 4).
    pairing: Arc<Mutex<Option<PairingSlot>>>,
    /// Monotonic generation source for pairing sessions.
    next_pairing_gen: AtomicU64,
    /// Accepted, allowlist-passed inbound app-control streams (tools.md section 3).
    ctrl_streams: AppStreamQueue,
    /// Accepted, allowlist-passed inbound sync streams (sync.md section 2). A
    /// separate queue from `ctrl_streams`, so neither plane's consumer can ever be
    /// handed the other's stream.
    sync_streams: AppStreamQueue,
}

impl Sidecar {
    /// Build and bind the iroh endpoint for this role.
    ///
    /// Arguments:
    ///     role: Listener or dialer.
    ///     secret_key: The persisted node identity.
    ///     config: Relay and connection configuration.
    ///     trust: The shared trust store (the allowlist on the listener).
    ///     backend_addr: TCP address the listener bridges accepted tunnels to.
    ///     bind_addr: Explicit bind address, or `None` for the iroh default. Tests
    ///         pass a loopback address so direct dialing works without a relay.
    ///     alpn: The data-plane ALPN both peers must match (transport spec 10).
    ///     public_addrs: Stable public addresses to advertise for the
    ///         directly-reachable posture (transport spec 6.4); empty for the
    ///         default outbound-only posture.
    #[allow(clippy::too_many_arguments)]
    pub async fn build(
        role: Role,
        secret_key: iroh::SecretKey,
        config: Config,
        trust: Arc<Mutex<TrustStore>>,
        backend_addr: SocketAddr,
        bind_addr: Option<SocketAddr>,
        alpn: Vec<u8>,
        public_addrs: Vec<SocketAddr>,
    ) -> anyhow::Result<Arc<Self>> {
        // The data ALPN is configurable, so refuse one that collides with an ALPN
        // routed elsewhere: it would either never reach the bridge or, worse, make a
        // trust-gated plane ambiguous (transport spec 10).
        if [PAIR_ALPN, CTRL_ALPN, SYNC_ALPN].contains(&alpn.as_slice()) {
            anyhow::bail!(
                "the data ALPN {:?} is reserved for another plane",
                String::from_utf8_lossy(&alpn)
            );
        }
        let endpoint = bind_endpoint(&secret_key, &config, bind_addr, &alpn).await?;

        let (events, _) = broadcast::channel(64);
        Ok(Arc::new(Self {
            endpoint: std::sync::RwLock::new(endpoint),
            secret_key,
            bind_addr,
            redial: std::sync::Mutex::new(RedialState::default()),
            role,
            trust,
            config,
            backend_addr,
            alpn,
            public_addrs,
            events,
            active_tunnels: Arc::new(AtomicUsize::new(0)),
            live: Arc::new(std::sync::Mutex::new(Vec::new())),
            next_live_id: AtomicU64::new(0),
            pairing: Arc::new(Mutex::new(None)),
            next_pairing_gen: AtomicU64::new(0),
            ctrl_streams: AppStreamQueue::new(),
            sync_streams: AppStreamQueue::new(),
        }))
    }

    /// The live endpoint. A cheap clone, so a caller never holds the swap lock
    /// across an await and a rebuild never waits on an in-flight dial.
    fn endpoint(&self) -> Endpoint {
        self.endpoint
            .read()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .clone()
    }

    /// The local sockets the live endpoint is bound to (changes after a
    /// rebuild that fell back to an ephemeral port).
    pub fn endpoint_bound_sockets(&self) -> Vec<SocketAddr> {
        self.endpoint().bound_sockets()
    }

    /// How many times this sidecar has replaced its endpoint (0 until the first
    /// self-heal rebuild).
    pub fn endpoint_generation(&self) -> u64 {
        self.redial
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .generation
    }

    /// Replace the self-heal thresholds. Tests use it for a short interval.
    pub fn set_redial_policy(&self, policy: RedialPolicy) {
        self.redial
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .policy = policy;
    }

    /// Record a successful connect: the endpoint works, so the run is over.
    fn note_dial_success(&self) {
        self.redial
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .failures = 0;
    }

    /// Record a failed connect and, on the dialer, rebuild the endpoint when the run
    /// reaches the threshold and the rebuild interval has passed.
    ///
    /// The rebuild keeps the secret key (so the node id is unchanged), the config and
    /// the bind address. The old endpoint is swapped out first, then closed in the
    /// background, so a concurrent dial either finishes on the old endpoint (and sees
    /// a connection error if the close wins) or starts on the new one. Nothing holds
    /// the swap lock across an await. The listener never rebuilds: its accept loop and
    /// inbound connections live on its endpoint.
    async fn note_dial_failure(&self, err: &ControlError, hint_relay: bool, hint_direct: usize) {
        let endpoint = self.endpoint();
        let (failures, should_rebuild) = {
            let mut state = self
                .redial
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            state.failures = state.failures.saturating_add(1);
            let due = self.role == Role::Dial
                && state.failures >= state.policy.threshold
                && state
                    .last_built
                    .is_none_or(|at| at.elapsed() >= state.policy.min_interval);
            let failures = state.failures;
            if due {
                // Claim the rebuild under the lock so concurrent failures cannot
                // each start one; a failed bind still waits out the interval.
                state.failures = 0;
                state.last_built = Some(std::time::Instant::now());
            }
            (failures, due)
        };
        // Observability for the next real occurrence (issue #68). The error code and
        // local path facts only: no keys, no peer ids, no addresses of the peer.
        warn!(
            code = ?err.code(),
            failures,
            hint_relay,
            hint_direct,
            local_sockets = endpoint.bound_sockets().len(),
            home_relay = endpoint.addr().relay_urls().next().is_some(),
            generation = self.endpoint_generation(),
            "dial failed"
        );
        if !should_rebuild {
            return;
        }
        // The old endpoint still holds a pinned port, so a same-address bind fails
        // with `SOTTO_IROH_BIND_PORT` set. Fall back to an ephemeral port once.
        let mut rebuilt =
            bind_endpoint(&self.secret_key, &self.config, self.bind_addr, &self.alpn).await;
        if let (Err(_), Some(addr)) = (&rebuilt, self.bind_addr) {
            if addr.port() != 0 {
                let mut ephemeral = addr;
                ephemeral.set_port(0);
                warn!("rebuild could not reuse the pinned bind port; using an ephemeral port");
                rebuilt =
                    bind_endpoint(&self.secret_key, &self.config, Some(ephemeral), &self.alpn)
                        .await;
            }
        }
        match rebuilt {
            Ok(fresh) => {
                let old = {
                    let mut slot = self
                        .endpoint
                        .write()
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    std::mem::replace(&mut *slot, fresh)
                };
                {
                    let mut state = self
                        .redial
                        .lock()
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    state.generation += 1;
                }
                warn!(
                    failures,
                    last_error = %err.message(),
                    "rebuilt the iroh endpoint after repeated dial failures"
                );
                tokio::spawn(async move { old.close().await });
            }
            Err(e) => {
                // Keep the old endpoint; the claim above already set the backoff.
                warn!(error = %e, "endpoint rebuild failed; keeping the current endpoint");
            }
        }
    }

    /// This node's role.
    pub fn role(&self) -> Role {
        self.role
    }

    /// The shared trust store (the allowlist on the listener).
    pub fn trust_store(&self) -> &Arc<Mutex<TrustStore>> {
        &self.trust
    }

    /// This node's NodeId, lowercase hex.
    pub fn node_id(&self) -> String {
        node_id_hex(&self.endpoint().id())
    }

    /// Subscribe to the server-to-client event stream.
    pub fn subscribe_events(&self) -> broadcast::Receiver<String> {
        self.events.subscribe()
    }

    /// This node's reachable address: NodeId plus relay and direct-address hints.
    ///
    /// Sourced from the endpoint's live discovered address (`Endpoint::addr`),
    /// not from static config, so the pairing ticket and `node.info` advertise a
    /// route that actually works. The old behavior reported `relay_url: null` on
    /// the default relay mode and a `0.0.0.0` bind wildcard as a direct address,
    /// producing an unroutable ticket on the outbound-only posture (issue #374).
    pub fn node_addr(&self) -> NodeAddrWire {
        let discovered = self.endpoint().addr();
        let discovered_relay = discovered.relay_urls().next().map(|u| u.to_string());
        let discovered_ips: Vec<SocketAddr> = discovered.ip_addrs().copied().collect();
        // A configured custom relay is the fallback when the endpoint has not yet
        // learned its home relay (e.g. before it has been online).
        let configured_relay = match self.config.relay.mode {
            RelayMode::Custom => self.config.relay.url.clone(),
            _ => None,
        };
        assemble_node_addr(
            self.node_id(),
            discovered_relay,
            configured_relay,
            &discovered_ips,
            &self.public_addrs,
            &self.endpoint().bound_sockets(),
        )
    }

    /// Build the `node.info` result.
    pub fn node_info(&self) -> NodeInfoResult {
        NodeInfoResult {
            node_id: self.node_id(),
            node_addr: self.node_addr(),
        }
    }

    /// Build the `status` result.
    pub async fn status(&self) -> StatusResult {
        let trusted_peers = self.trust.lock().await.list().len();
        // Reflect the real endpoint health rather than a constant (transport spec
        // 2.6): bound means at least one local socket is open, and relay_connected
        // reflects the live home-relay connection state (empty, hence false, when
        // the relay is disabled or no relay has connected yet).
        let bound = !self.endpoint().bound_sockets().is_empty();
        let relay_connected = self
            .endpoint()
            .home_relay_status()
            .get()
            .iter()
            .any(|status| status.is_connected());
        StatusResult {
            bound,
            relay_connected,
            trusted_peers,
            active_tunnels: self.active_tunnels.load(Ordering::SeqCst),
        }
    }

    /// Run the listener accept loop until the endpoint closes.
    pub async fn run_listener(self: Arc<Self>) {
        while let Some(incoming) = self.endpoint().accept().await {
            let me = Arc::clone(&self);
            tokio::spawn(async move {
                if let Err(e) = me.handle_incoming(incoming).await {
                    warn!(error = %e, "inbound tunnel failed");
                }
            });
        }
    }

    /// Accept one inbound connection, enforce the allowlist, and bridge it.
    async fn handle_incoming(self: Arc<Self>, incoming: Incoming) -> anyhow::Result<()> {
        let conn = incoming.accept()?.await?;

        // Route by ALPN, exhaustively: a pairing dial is handled by the open offer
        // (if any), an app-control or sync dial is queued for its own local
        // consumer, the data ALPN is bridged to the backend, and anything else is
        // closed. The data, control, and sync routes all gate on the allowlist.
        match route_alpn(conn.alpn(), &self.alpn) {
            AlpnRoute::Pair => self.handle_pairing_incoming(conn).await,
            AlpnRoute::App(kind) => self.handle_app_stream_incoming(conn, kind).await,
            AlpnRoute::Data => self.handle_data_incoming(conn).await,
            AlpnRoute::Unknown => {
                debug!(alpn = %String::from_utf8_lossy(conn.alpn()), "closing an unrouted ALPN");
                conn.close(VarInt::from_u32(CLOSE_UNKNOWN_ALPN), b"unknown_alpn");
                Ok(())
            }
        }
    }

    /// Admit one inbound data-plane connection by the allowlist and bridge it to
    /// the backend (transport spec 5.2).
    async fn handle_data_incoming(self: Arc<Self>, conn: Connection) -> anyhow::Result<()> {
        let remote = conn.remote_id();
        let remote_hex = node_id_hex(&remote);

        // Allowlist enforcement: drop before any data flows (transport spec 5.2).
        // The close code distinguishes a revoked peer from an unknown one so the
        // dialer can surface `peer_revoked` versus `peer_not_allowed`. The live
        // connection is registered while still holding the trust lock, so a
        // concurrent `trust.revoke` cannot slip between the check and the
        // registration and leave a revoked connection bridged (transport 5.3).
        let (live_guard, stamped) = {
            let mut trust = self.trust.lock().await;
            if trust.is_revoked(&remote_hex) {
                debug!(peer = %remote_hex, "rejecting revoked peer");
                conn.close(VarInt::from_u32(CLOSE_PEER_REVOKED), b"peer_revoked");
                return Ok(());
            }
            if !trust.is_allowed(&remote_hex) {
                debug!(peer = %remote_hex, "rejecting unknown peer");
                conn.close(
                    VarInt::from_u32(CLOSE_PEER_NOT_ALLOWED),
                    b"peer_not_allowed",
                );
                return Ok(());
            }
            let dirty = trust.mark_seen(&remote_hex);
            let guard = self.register_live(&remote_hex, conn.clone());
            (guard, dirty)
        };
        if stamped {
            persist_last_seen(&self.trust);
        }

        // Signal acceptance on a dedicated uni stream so the dialer's `tunnel.open`
        // can tell "allowed" from a rejection close without waiting on the opaque
        // data stream. Sent before any data flows and kept off the data stream.
        match conn.open_uni().await {
            Ok(mut ack) => {
                let _ = ack.write_all(&[1u8]).await;
                let _ = ack.finish();
            }
            Err(e) => {
                debug!(peer = %remote_hex, error = %e, "could not send accept ack");
                return Ok(());
            }
        }

        let direct = conn_is_direct(&conn);
        let _ = self.events.send(event_line(
            "peer.connected",
            json!({"node_id": remote_hex, "direct": direct}),
        ));
        let _ = self.events.send(event_line(
            "tunnel.accepted",
            json!({"node_id": remote_hex}),
        ));

        let (send, mut recv) = conn.accept_bi().await?;

        // Stamp the authenticated peer's EndpointId onto the request head as
        // `X-Sotto-Peer` before forwarding, so the orchestrator's fail-closed peer
        // check is satisfied by the sidecar (the trust boundary) rather than the
        // client (issue #375). Any client-supplied copy is stripped so a trusted
        // peer cannot spoof another's identity. This is HTTP-only and conditional:
        // if the first bytes are not an HTTP request the data plane stays fully
        // opaque and the bytes pass through untouched, so a non-HTTP tunnel (or a
        // raw byte round trip) is unaffected. The chat data plane opens one tunnel
        // per request, so stamping the first request head covers it; a keep-alive
        // reuse of the same tunnel for a second request is not a shape the current
        // clients produce.
        let prelude = read_and_stamp(&mut recv, &remote_hex).await?;
        let mut backend = tokio::net::TcpStream::connect(self.backend_addr).await?;
        if !prelude.is_empty() {
            backend.write_all(&prelude).await?;
        }

        // Full-duplex copy so a half-close on either side propagates end to end: a
        // backend that frames a request by EOF, and SSE responses, both depend on
        // this. `copy_bidirectional` shuts down each writer when its paired reader
        // reaches EOF, which `tokio::io::copy` does not do.
        let _guard = TunnelGuard::new(&self.active_tunnels);
        let mut peer = tokio::io::join(recv, send);
        let copy = tokio::io::copy_bidirectional(&mut peer, &mut backend).await;
        drop(live_guard);
        copy?;

        // Let the dialer drain the final bytes and close the connection before we
        // drop it. Dropping an iroh Connection closes it immediately, which can
        // truncate finished-stream data the peer has not yet read.
        drop(peer);
        let _ = tokio::time::timeout(GRACEFUL_CLOSE, conn.closed()).await;
        Ok(())
    }

    /// Dial a trusted peer by NodeId and open a data tunnel (dialer side).
    ///
    /// Arguments:
    ///     node_id_hex: The peer's NodeId, lowercase hex.
    ///     hint: Optional reachability hints (direct addresses and relay URL). In
    ///         production the NodeId resolves via the relay; offline tests pass the
    ///         listener's direct addresses so no external network is needed.
    ///     alpn: Optional explicit data-plane ALPN (transport spec 8.3). Absent or
    ///         empty falls back to this sidecar's configured data ALPN.
    pub async fn open_tunnel(
        &self,
        node_id_hex: &str,
        hint: Option<NodeAddrWire>,
        alpn: Option<&str>,
    ) -> Result<Tunnel, ControlError> {
        // An explicit ALPN (transport spec 8.3) selects the protocol; an absent or
        // empty value falls back to this sidecar's configured data ALPN.
        let alpn_bytes: &[u8] = match alpn {
            Some(a) if !a.is_empty() => a.as_bytes(),
            _ => &self.alpn,
        };
        let (conn, send, recv, relay_url) =
            self.dial_admitted(node_id_hex, hint, alpn_bytes).await?;
        let direct = conn_is_direct(&conn);
        Ok(Tunnel {
            conn,
            send,
            recv,
            direct,
            relay_url,
        })
    }

    /// Open an app-control message stream to a trusted peer (dialer side, tools.md
    /// section 3). Dials the peer on [`CTRL_ALPN`], waits for the listener's
    /// allowlist acceptance, and returns the framed stream.
    ///
    /// Contract: the dialer must send the first frame. QUIC does not reveal a
    /// bidirectional stream to the peer until its opener writes, so the listener's
    /// [`Sidecar::take_control_streams`] surfaces this stream only after the dialer
    /// sends. The phone's `caps.report` on connect (tools.md section 4.3) is that
    /// opening frame, so a Mac-initiated `tool.invoke` is never the first message on
    /// a fresh control connection; a consumer that waits to receive before ever
    /// sending would stall until the listener's control-stream deadline
    /// (`config.connect.ctrl_stream_deadline_ms`).
    ///
    /// Arguments:
    ///     node_id_hex: The peer's NodeId, lowercase hex.
    ///     hint: Optional reachability hints (direct addresses and relay URL); as
    ///         with a data tunnel, offline tests pass the listener's direct
    ///         addresses so no external network is needed.
    pub async fn open_control_stream(
        &self,
        node_id_hex: &str,
        hint: Option<NodeAddrWire>,
    ) -> Result<ControlStream, ControlError> {
        let (conn, send, recv, _relay_url) =
            self.dial_admitted(node_id_hex, hint, CTRL_ALPN).await?;
        let direct = conn_is_direct(&conn);
        Ok(ControlStream {
            _conn: conn,
            send,
            recv,
            direct,
            peer_node_id: node_id_hex.to_string(),
            kind: AppStreamKind::Ctrl,
            _live: None,
        })
    }

    /// Dial a trusted peer on `alpn`, open the bidirectional stream, and wait for
    /// the listener's admission verdict (dialer side; transport spec 5.2, 5.3).
    ///
    /// Shared by every dialer-side open so the trust check and the verdict mapping
    /// exist once. Returns the connection, the stream halves, and the relay URL the
    /// hint named (if any).
    async fn dial_admitted(
        &self,
        node_id_hex: &str,
        hint: Option<NodeAddrWire>,
        alpn: &[u8],
    ) -> Result<(Connection, SendStream, RecvStream, Option<String>), ControlError> {
        let peer = parse_node_id_hex(node_id_hex)
            .map_err(|e| ControlError::new(Code::BadParams, e.to_string()))?;

        // A dialer only dials peers it trusts. Distinguish a revoked peer from one
        // that was never paired so the UI can say which (transport spec 5.3).
        {
            let trust = self.trust.lock().await;
            if trust.is_revoked(node_id_hex) {
                return Err(ControlError::new(Code::PeerRevoked, "peer was revoked"));
            }
            if !trust.is_allowed(node_id_hex) {
                return Err(ControlError::new(
                    Code::NotPaired,
                    "peer is not in the trust store",
                ));
            }
        }

        let mut addr = EndpointAddr::new(peer);
        let mut relay_url = None;
        if let Some(hint) = hint {
            for direct in hint.direct_addresses {
                if let Ok(sock) = direct.parse::<SocketAddr>() {
                    addr = addr.with_ip_addr(sock);
                }
            }
            if let Some(url) = hint.relay_url {
                if let Ok(parsed) = url.parse::<RelayUrl>() {
                    addr = addr.with_relay_url(parsed);
                    relay_url = Some(url);
                }
            }
        }

        let timeout = Duration::from_millis(self.config.connect.dial_timeout_ms);
        let hint_relay = relay_url.is_some();
        let hint_direct = addr.ip_addrs().count();
        let connected = tokio::time::timeout(timeout, self.endpoint().connect(addr, alpn)).await;
        let conn = match connected {
            Err(_) => {
                let err = ControlError::new(Code::DialTimeout, "dial deadline exceeded");
                self.note_dial_failure(&err, hint_relay, hint_direct).await;
                return Err(err);
            }
            Ok(Err(e)) => {
                let err = map_connect_error(e);
                // A verdict from the peer (refused, revoked) proves the path works.
                if matches!(err.code(), Code::PeerNotAllowed | Code::PeerRevoked) {
                    self.note_dial_success();
                } else {
                    self.note_dial_failure(&err, hint_relay, hint_direct).await;
                }
                return Err(err);
            }
            Ok(Ok(conn)) => {
                self.note_dial_success();
                conn
            }
        };

        let (send, recv) = establish(&conn).await?;
        Ok((conn, send, recv, relay_url))
    }

    /// The accepted-stream queue for `kind`.
    fn app_queue(&self, kind: AppStreamKind) -> &AppStreamQueue {
        match kind {
            AppStreamKind::Ctrl => &self.ctrl_streams,
            AppStreamKind::Sync => &self.sync_streams,
        }
    }

    /// Take the receiver of accepted inbound control streams (tools.md section 3),
    /// returning it once; later calls return `None`. The local consumer (the
    /// orchestrator-side bridge) drains it to service tool dispatch. Only the
    /// listener ever produces on it.
    pub fn take_control_streams(&self) -> Option<mpsc::Receiver<ControlStream>> {
        self.take_app_streams(AppStreamKind::Ctrl)
    }

    /// Take the receiver of accepted inbound streams of `kind`, returning it once;
    /// later calls return `None`. Each kind has its own receiver, so a consumer of
    /// one plane never sees the other's streams. Only the listener produces on it.
    pub fn take_app_streams(&self, kind: AppStreamKind) -> Option<mpsc::Receiver<ControlStream>> {
        self.app_queue(kind)
            .rx
            .lock()
            .ok()
            .and_then(|mut guard| guard.take())
    }

    /// Await the next accepted inbound control stream for the local-socket
    /// `control.attach` path (tools.md section 3). Equivalent to
    /// [`Sidecar::accept_app_stream`] with [`AppStreamKind::Ctrl`].
    pub async fn accept_control_stream(&self) -> Result<ControlStream, ControlError> {
        self.accept_app_stream(AppStreamKind::Ctrl).await
    }

    /// Await the next accepted inbound stream of `kind` for the local-socket
    /// `control.attach` path. Blocks until the listener surfaces one, so the caller
    /// answers its local socket only once a real peer stream exists to relay.
    ///
    /// The receiver is taken from [`Sidecar::take_app_streams`] on first call and
    /// held on the sidecar, so successive attaches pull successive streams. The two
    /// consumption paths are mutually exclusive by deployment: if an in-process Rust
    /// consumer already took the receiver, this returns an internal error rather
    /// than racing it.
    ///
    /// A queued stream whose connection has already closed (the peer left, or
    /// `trust.revoke` tore it down while it waited) is discarded rather than handed
    /// out, so a consumer is never attached to a peer the listener no longer admits.
    ///
    /// Cancel-safe: dropping the future (as `control.attach` does when its local
    /// client disconnects) takes no stream, and the receiver stays on the sidecar
    /// for the next attach.
    pub async fn accept_app_stream(
        &self,
        kind: AppStreamKind,
    ) -> Result<ControlStream, ControlError> {
        let mut guard = self.app_queue(kind).attach_rx.lock().await;
        if guard.is_none() {
            *guard = Some(self.take_app_streams(kind).ok_or_else(|| {
                ControlError::new(Code::Internal, "app-stream receiver already taken")
            })?);
        }
        let rx = guard.as_mut().expect("attach receiver filled above");
        loop {
            let stream = rx
                .recv()
                .await
                .ok_or_else(|| ControlError::new(Code::Internal, "app-stream channel closed"))?;
            if stream._conn.close_reason().is_some() {
                debug!(peer = %stream.peer_node_id, kind = ?kind, "discarding a closed queued stream");
                continue;
            }
            return Ok(stream);
        }
    }

    /// Accept one inbound app-level connection of `kind`, enforce the allowlist,
    /// and queue the stream for that kind's local consumer (tools.md section 3.1,
    /// sync.md section 2). The same NodeId gate as the data plane runs before any
    /// byte flows, and both kinds share every step of it.
    async fn handle_app_stream_incoming(
        self: Arc<Self>,
        conn: Connection,
        kind: AppStreamKind,
    ) -> anyhow::Result<()> {
        let remote_hex = node_id_hex(&conn.remote_id());

        // Allowlist enforcement, holding the trust lock across registration so a
        // concurrent `trust.revoke` cannot slip a revoked peer past the check and
        // leave a stream bridged (transport spec 5.2, 5.3).
        let (live_guard, stamped) = {
            let mut trust = self.trust.lock().await;
            if trust.is_revoked(&remote_hex) {
                debug!(peer = %remote_hex, kind = ?kind, "rejecting revoked peer");
                conn.close(VarInt::from_u32(CLOSE_PEER_REVOKED), b"peer_revoked");
                return Ok(());
            }
            if !trust.is_allowed(&remote_hex) {
                debug!(peer = %remote_hex, kind = ?kind, "rejecting unknown peer");
                conn.close(
                    VarInt::from_u32(CLOSE_PEER_NOT_ALLOWED),
                    b"peer_not_allowed",
                );
                return Ok(());
            }
            let dirty = trust.mark_seen(&remote_hex);
            let guard = self.register_live(&remote_hex, conn.clone());
            (guard, dirty)
        };
        if stamped {
            persist_last_seen(&self.trust);
        }

        // Signal acceptance on a uni stream, mirroring the data plane, so the
        // dialer resolves before its first frame and an allowlist rejection is told
        // apart from a slow start.
        match conn.open_uni().await {
            Ok(mut ack) => {
                // A failed ack write means the connection is already gone; do not fall
                // through to accept_bi (which would only wait out the deadline).
                if let Err(e) = ack.write_all(&[1u8]).await {
                    debug!(peer = %remote_hex, kind = ?kind, error = %e, "could not write accept ack");
                    return Ok(());
                }
                let _ = ack.finish();
            }
            Err(e) => {
                debug!(peer = %remote_hex, kind = ?kind, error = %e, "could not open accept ack");
                return Ok(());
            }
        }

        // The dialer opens the message stream and sends its first frame; bound the
        // wait so a peer that connects but never speaks cannot wedge this task.
        let deadline = Duration::from_millis(self.config.connect.ctrl_stream_deadline_ms);
        let (send, recv) = match tokio::time::timeout(deadline, conn.accept_bi()).await {
            Ok(Ok(streams)) => streams,
            Ok(Err(e)) => {
                debug!(peer = %remote_hex, kind = ?kind, error = %e, "stream setup failed");
                return Ok(());
            }
            Err(_) => {
                debug!(peer = %remote_hex, kind = ?kind, "stream setup timed out");
                conn.close(VarInt::from_u32(0), b"stream idle");
                return Ok(());
            }
        };

        let direct = conn_is_direct(&conn);
        let stream = ControlStream {
            _conn: conn,
            send,
            recv,
            direct,
            peer_node_id: remote_hex.clone(),
            kind,
            _live: Some(live_guard),
        };
        // Hand the stream to this kind's local consumer. A full channel means the
        // consumer is slow or not draining yet (the orchestrator may be unattached);
        // log it rather than stalling silently, then apply backpressure by awaiting
        // instead of dropping a trusted peer. A closed channel means no consumer will
        // ever take it, so drop the connection (the phone reconnects).
        let tx = &self.app_queue(kind).tx;
        match tx.try_send(stream) {
            Ok(()) => {}
            Err(mpsc::error::TrySendError::Full(stream)) => {
                warn!(peer = %remote_hex, kind = ?kind, "stream consumer is not keeping up; applying backpressure");
                let _ = tx.send(stream).await;
            }
            Err(mpsc::error::TrySendError::Closed(_)) => {
                warn!(peer = %remote_hex, kind = ?kind, "no stream consumer attached; dropping the connection");
            }
        }
        Ok(())
    }

    /// Whether a dialer-side `tunnel.open` with this `alpn` opens a data tunnel:
    /// an absent or empty ALPN means this sidecar's configured data ALPN. Only data
    /// tunnels count toward `status.active_tunnels`; a sync stream the phone opens
    /// through `tunnel.open` does not (transport spec 2.6).
    pub fn is_data_alpn(&self, alpn: Option<&str>) -> bool {
        match alpn {
            Some(a) if !a.is_empty() => a.as_bytes() == self.alpn.as_slice(),
            _ => true,
        }
    }

    /// Acquire an active-tunnel gauge guard for a dialer-side tunnel. The count
    /// is released when the returned guard drops, including on task cancellation.
    pub fn tunnel_guard(&self) -> TunnelGuard {
        TunnelGuard::new(&self.active_tunnels)
    }

    /// Register a live inbound data connection for revocation teardown, returning
    /// a guard that unregisters it when the bridge task ends.
    fn register_live(&self, node_id: &str, conn: Connection) -> LiveGuard {
        let id = self.next_live_id.fetch_add(1, Ordering::SeqCst);
        if let Ok(mut live) = self.live.lock() {
            live.push(LiveConn {
                id,
                node_id: node_id.to_string(),
                conn,
            });
        }
        LiveGuard {
            id,
            live: Arc::clone(&self.live),
        }
    }

    /// Broadcast a server-to-client event to every connected control client.
    fn emit_event(&self, event: &str, data: Value) {
        let _ = self.events.send(event_line(event, data));
    }

    /// Derive the pairing SAS for `conn` from its TLS exporter (transport 4.3).
    fn derive_sas(&self, conn: &Connection) -> Result<String, ControlError> {
        let mut exported = [0u8; 32];
        conn.export_keying_material(&mut exported, pair::SAS_EXPORT_LABEL, b"")
            .map_err(|e| ControlError::new(Code::Internal, format!("sas export: {e:?}")))?;
        let me = self.endpoint().id();
        let peer = conn.remote_id();
        Ok(sas_digits(&exported, me.as_bytes(), peer.as_bytes()))
    }

    /// Revoke a peer: mark it revoked in the trust store and immediately tear down
    /// any live connection from it (transport spec 5.3).
    ///
    /// Returns:
    ///     `(found, torn_down)` where `found` is whether the peer was in the store
    ///     and `torn_down` is how many live connections were dropped.
    pub async fn revoke_peer(&self, node_id: &str) -> anyhow::Result<(bool, usize)> {
        // Hold the trust lock across the teardown so it serializes with the
        // accept path, which registers a live connection under the same lock.
        // That closes the race where a connection admitted just before the revoke
        // could otherwise be registered just after the scan (transport 5.3).
        let mut trust = self.trust.lock().await;
        // Persist the revocation. Capture the outcome but do not `?`-return yet:
        // even if the write fails (full disk, read-only mount), we still tear down
        // any live connection so a persist fault cannot leave a revoked peer
        // bridged and streaming (transport spec 5.3).
        let persisted = trust.revoke(node_id);
        let mut torn_down = 0;
        if let Ok(mut live) = self.live.lock() {
            live.retain(|c| {
                if c.node_id == node_id {
                    c.conn
                        .close(VarInt::from_u32(CLOSE_PEER_REVOKED), b"peer_revoked");
                    torn_down += 1;
                    false
                } else {
                    true
                }
            });
        }
        drop(trust);
        match persisted {
            Ok(true) => Ok((true, torn_down)),
            Ok(false) => Ok((false, torn_down)),
            // Teardown ran; surface the persist failure but note the count so the
            // partial success is visible rather than looking like a total failure.
            Err(e) => Err(e.context(format!(
                "revocation of {node_id} tore down {torn_down} live connection(s) but did not persist"
            ))),
        }
    }

    /// Open a pairing offer: start a single-use window (default 120s) and return
    /// the ticket (transport spec 4.2, 4.4). The listener side of pairing.
    ///
    /// Arguments:
    ///     label: Human label recorded for the peer once pairing completes.
    ///     window_s: Optional override for the offer window, in seconds; the
    ///         window is a documented tunable (transport spec 4.4).
    pub async fn pair_offer(
        self: &Arc<Self>,
        label: String,
        window_s: Option<u64>,
    ) -> Result<Value, ControlError> {
        if self.role != Role::Listen {
            return Err(ControlError::new(
                Code::UnknownMethod,
                "pair.offer is listener-only",
            ));
        }
        let window_s = window_s.unwrap_or(DEFAULT_WINDOW_S);
        let gen = self.next_pairing_gen.fetch_add(1, Ordering::SeqCst);
        {
            let mut guard = self.pairing.lock().await;
            if guard.is_some() {
                return Err(ControlError::new(
                    Code::AlreadyPairing,
                    "a pairing session is already active",
                ));
            }
            let mut nonce = [0u8; NONCE_LEN];
            rand::fill(&mut nonce[..]);
            let expires_at = unix_now() + window_s as i64;
            let (deliver, deliver_rx) = oneshot::channel();
            *guard = Some(PairingSlot {
                gen,
                state: Pairing::Offered {
                    nonce,
                    expires_at,
                    deliver,
                },
            });

            let me = Arc::clone(self);
            tokio::spawn(async move { me.run_offer(gen, deliver_rx, expires_at, label).await });
            // Close the offer (or a stalled confirm) on expiry so the slot frees
            // and a later `pair.offer` is not stuck at `already_pairing` (4.4).
            self.spawn_pairing_expiry(gen, Duration::from_secs(window_s));

            let addr = self.node_addr();
            let nonce_hex = HEXLOWER.encode(&nonce);
            // Bound the direct-address hints so the QR stays sparse enough for a
            // phone camera to decode (issue #381, follow-up to #374). When a relay
            // is present it is the connectivity guarantee and iroh hole-punches the
            // real direct path afterward, so the hints are optional and are capped;
            // with no relay they are the only way in and are all kept.
            let has_relay = addr.relay_url.is_some();
            let direct_addresses = ticket_direct_addresses(&addr.direct_addresses, has_relay);
            let ticket = Ticket {
                node_id: addr.node_id,
                relay_url: addr.relay_url,
                direct_addresses,
                nonce: nonce_hex.clone(),
                expires_at,
            };
            Ok(json!({
                "ticket": ticket.encode(),
                "window_s": window_s,
                "nonce": nonce_hex,
            }))
        }
    }

    /// The offer driver: await an inbound pairing connection, validate its nonce,
    /// derive and publish the SAS, then run the confirm exchange.
    ///
    /// A connection that presents the wrong nonce (a forged or replayed ticket)
    /// is rejected and the offer is re-armed, so a NodeId holder cannot burn the
    /// one-shot offer slot and grief the legitimate dialer out of the window
    /// (transport spec 4.4). The loop ends when the window expires or a valid
    /// connection advances the session to Confirming.
    async fn run_offer(
        self: Arc<Self>,
        gen: u64,
        deliver_rx: oneshot::Receiver<PairConn>,
        expires_at: i64,
        label: String,
    ) {
        let mut deliver_rx = deliver_rx;
        loop {
            let Ok(PairConn {
                conn,
                expected_nonce,
            }) = deliver_rx.await
            else {
                self.clear_pairing_if(gen).await;
                return;
            };

            // Bound stream setup by the offer's remaining life so a delivered
            // connection that never opens its bi stream cannot wedge the one-shot
            // slot for the rest of the window (transport spec 4.4).
            let accepted =
                tokio::time::timeout(pair_stream_deadline(expires_at), conn.accept_bi()).await;
            let Ok(Ok((mut send, mut recv))) = accepted else {
                // The delivered connection stalled on or failed to open its stream.
                // Close it and re-arm so a broken, stalled, or forged connection
                // cannot consume the one-shot offer.
                conn.close(VarInt::from_u32(CLOSE_NO_OFFER), b"pairing stream stalled");
                match self.rearm_offer(gen, expected_nonce, expires_at).await {
                    Some(rx) => {
                        deliver_rx = rx;
                        continue;
                    }
                    None => return,
                }
            };

            // The dialer presents the ticket nonce first; a mismatch (a replayed
            // or forged ticket) is gated out before any SAS is shown, and the
            // offer is re-armed so the forged connection cannot burn the slot. The
            // read is bounded so a connection that opens its stream but never sends
            // the nonce is treated as a stall, not an indefinite hold on the slot.
            let mut got = [0u8; NONCE_LEN];
            let nonce_read =
                tokio::time::timeout(pair_stream_deadline(expires_at), recv.read_exact(&mut got))
                    .await;
            if !matches!(nonce_read, Ok(Ok(_))) || got != expected_nonce {
                let _ = send.write_all(&[gate::NO]).await;
                let _ = send.finish();
                conn.close(VarInt::from_u32(CLOSE_NO_OFFER), b"nonce mismatch");
                match self.rearm_offer(gen, expected_nonce, expires_at).await {
                    Some(rx) => {
                        deliver_rx = rx;
                        continue;
                    }
                    None => return,
                }
            }
            if send.write_all(&[gate::OK]).await.is_err() {
                self.clear_pairing_if(gen).await;
                return;
            }

            let Ok(digits) = self.derive_sas(&conn) else {
                self.clear_pairing_if(gen).await;
                return;
            };
            let peer_id = node_id_hex(&conn.remote_id());

            let (confirm, confirm_rx) = oneshot::channel();
            let (outcome_tx, outcome) = oneshot::channel();
            {
                let mut guard = self.pairing.lock().await;
                // Only advance to Confirming if the offer is still ours; the expiry
                // timer may have cleared it out from under us.
                if guard.as_ref().map(|s| s.gen) != Some(gen) {
                    conn.close(VarInt::from_u32(CLOSE_NO_OFFER), b"offer expired");
                    return;
                }
                *guard = Some(PairingSlot {
                    gen,
                    state: Pairing::Confirming { confirm, outcome },
                });
            }
            self.emit_event(
                "pairing.sas",
                json!({"digits": digits, "peer_node_id": peer_id}),
            );

            // The peer being paired is a dialer (transport spec 5.1 `role`).
            let result = run_confirm(
                &self.trust,
                conn,
                send,
                recv,
                confirm_rx,
                &peer_id,
                "dialer",
                &label,
            )
            .await;
            let _ = outcome_tx.send(result);
            return;
        }
    }

    /// Re-install the open offer after a forged or broken inbound connection
    /// consumed its one-shot slot, so a NodeId holder cannot grief a legitimate
    /// dialer by burning the offer with a wrong nonce (transport spec 4.4).
    ///
    /// Returns a fresh delivery receiver when the slot still holds this session's
    /// generation and the window is open, or `None` when the window has expired or
    /// a newer session took the slot (in which case the caller stops).
    async fn rearm_offer(
        &self,
        gen: u64,
        nonce: [u8; NONCE_LEN],
        expires_at: i64,
    ) -> Option<oneshot::Receiver<PairConn>> {
        if unix_now() > expires_at {
            self.clear_pairing_if(gen).await;
            return None;
        }
        let mut guard = self.pairing.lock().await;
        // Only re-arm if the slot still holds our placeholder generation. The
        // expiry timer or a cancel may have cleared it, or a newer session (higher
        // generation) may already have taken it.
        if guard.as_ref().map(|s| s.gen) != Some(gen) {
            return None;
        }
        let (deliver, deliver_rx) = oneshot::channel();
        *guard = Some(PairingSlot {
            gen,
            state: Pairing::Offered {
                nonce,
                expires_at,
                deliver,
            },
        });
        Some(deliver_rx)
    }

    /// Accept a pairing ticket: dial the offerer on the pairing ALPN, exchange the
    /// nonce, derive the SAS, and return it for the human to compare (transport
    /// spec 4.2). The dialer side of pairing.
    pub async fn pair_accept(
        self: &Arc<Self>,
        ticket_str: &str,
        label: String,
    ) -> Result<Value, ControlError> {
        if self.role != Role::Dial {
            return Err(ControlError::new(
                Code::UnknownMethod,
                "pair.accept is dialer-only",
            ));
        }
        let ticket = Ticket::decode(ticket_str)
            .map_err(|e| ControlError::new(Code::BadParams, format!("ticket: {e}")))?;
        if unix_now() > ticket.expires_at {
            return Err(ControlError::new(
                Code::PairingExpired,
                "the pairing ticket has expired",
            ));
        }

        let peer = parse_node_id_hex(&ticket.node_id)
            .map_err(|e| ControlError::new(Code::BadParams, e.to_string()))?;
        let nonce = HEXLOWER
            .decode(ticket.nonce.as_bytes())
            .ok()
            .and_then(|b| <[u8; NONCE_LEN]>::try_from(b).ok())
            .ok_or_else(|| ControlError::new(Code::BadParams, "ticket nonce is malformed"))?;

        // Reserve the slot before dialing so a concurrent `pair.accept` fails with
        // `already_pairing` rather than racing to overwrite this session's channels.
        let gen = self.next_pairing_gen.fetch_add(1, Ordering::SeqCst);
        {
            let mut guard = self.pairing.lock().await;
            if guard.is_some() {
                return Err(ControlError::new(
                    Code::AlreadyPairing,
                    "a pairing session is already active",
                ));
            }
            *guard = Some(PairingSlot {
                gen,
                state: Pairing::Dialing,
            });
        }
        // Bound the reservation (and any later confirm) by the ticket's remaining
        // life, so a failed dial or an abandoned confirm cannot wedge the slot.
        let remaining = (ticket.expires_at - unix_now()).max(0) as u64;
        self.spawn_pairing_expiry(gen, Duration::from_secs(remaining));

        // From here any early return must free the reservation.
        let outcome = self
            .dial_and_confirm(gen, peer, nonce, &ticket, label)
            .await;
        if outcome.is_err() {
            self.clear_pairing_if(gen).await;
        }
        outcome
    }

    /// Drive `pair.accept` past the reservation: dial the offerer, exchange the
    /// nonce, derive the SAS, and hand off to the confirm driver.
    async fn dial_and_confirm(
        self: &Arc<Self>,
        gen: u64,
        peer: iroh::PublicKey,
        nonce: [u8; NONCE_LEN],
        ticket: &Ticket,
        label: String,
    ) -> Result<Value, ControlError> {
        let mut addr = EndpointAddr::new(peer);
        for direct in &ticket.direct_addresses {
            if let Ok(sock) = direct.parse::<SocketAddr>() {
                addr = addr.with_ip_addr(sock);
            }
        }
        if let Some(url) = ticket.relay_url.as_deref() {
            if let Ok(parsed) = url.parse::<RelayUrl>() {
                addr = addr.with_relay_url(parsed);
            }
        }

        let timeout = Duration::from_millis(self.config.connect.dial_timeout_ms);
        let conn =
            match tokio::time::timeout(timeout, self.endpoint().connect(addr, PAIR_ALPN)).await {
                Err(_) => {
                    return Err(ControlError::new(
                        Code::DialTimeout,
                        "pairing dial timed out",
                    ))
                }
                Ok(Err(e)) => return Err(map_pair_connect_error(e)),
                Ok(Ok(conn)) => conn,
            };

        let (send, recv) = present_nonce(&conn, &nonce, ticket.expires_at).await?;

        let digits = self.derive_sas(&conn)?;
        let peer_id = node_id_hex(&conn.remote_id());

        let (confirm, confirm_rx) = oneshot::channel();
        let (outcome_tx, outcome) = oneshot::channel();
        {
            let mut guard = self.pairing.lock().await;
            // Advance our own reservation to Confirming; if the expiry timer or a
            // cancel cleared it, abort rather than resurrect a dead session.
            if guard.as_ref().map(|s| s.gen) != Some(gen) {
                conn.close(VarInt::from_u32(0), b"pairing expired");
                return Err(ControlError::new(
                    Code::PairingExpired,
                    "the pairing window closed before confirmation",
                ));
            }
            *guard = Some(PairingSlot {
                gen,
                state: Pairing::Confirming { confirm, outcome },
            });
        }
        self.emit_event(
            "pairing.sas",
            json!({"digits": digits, "peer_node_id": peer_id}),
        );

        // The peer being paired is a listener (transport spec 5.1 `role`).
        let trust = Arc::clone(&self.trust);
        let peer_for_task = peer_id.clone();
        tokio::spawn(async move {
            let result = run_confirm(
                &trust,
                conn,
                send,
                recv,
                confirm_rx,
                &peer_for_task,
                "listener",
                &label,
            )
            .await;
            let _ = outcome_tx.send(result);
        });

        Ok(json!({"sas": digits, "peer_node_id": peer_id}))
    }

    /// Commit or reject the active pairing after the human compared the SAS.
    pub async fn pair_confirm(&self, matched: bool) -> Result<Value, ControlError> {
        let (confirm, outcome) = self.take_confirming().await?;
        let _ = confirm.send(matched);
        match outcome.await {
            Ok(PairOutcome::Trusted(node_id)) => Ok(json!({"trusted_node_id": node_id})),
            _ => Err(ControlError::new(
                Code::PairingMismatch,
                "the short-auth-string did not match on both sides",
            )),
        }
    }

    /// Abort the active pairing, telling the peer's pending confirm it failed.
    pub async fn pair_cancel(&self) -> Result<Value, ControlError> {
        match self.take_confirming().await {
            Ok((confirm, outcome)) => {
                let _ = confirm.send(false);
                let _ = outcome.await;
                Ok(json!({"cancelled": true}))
            }
            // No confirming session: drop any open offer so a fresh one can start.
            Err(_) => {
                self.clear_pairing().await;
                Ok(json!({"cancelled": true}))
            }
        }
    }

    /// Take the active confirming session's channels, clearing the slot.
    async fn take_confirming(
        &self,
    ) -> Result<(oneshot::Sender<bool>, oneshot::Receiver<PairOutcome>), ControlError> {
        let mut guard = self.pairing.lock().await;
        match guard.take() {
            Some(PairingSlot {
                state: Pairing::Confirming { confirm, outcome },
                ..
            }) => Ok((confirm, outcome)),
            other => {
                *guard = other;
                Err(ControlError::new(
                    Code::BadParams,
                    "no pairing is awaiting confirmation",
                ))
            }
        }
    }

    /// Clear the active pairing slot unconditionally.
    async fn clear_pairing(&self) {
        *self.pairing.lock().await = None;
    }

    /// Clear the pairing slot only if it still holds session `gen`, so a driver or
    /// timer never tears down a newer session that reused the slot.
    async fn clear_pairing_if(&self, gen: u64) {
        let mut guard = self.pairing.lock().await;
        if guard.as_ref().map(|s| s.gen) == Some(gen) {
            *guard = None;
        }
    }

    /// Close the active pairing session on window expiry, freeing the slot unless a
    /// newer session (higher generation) already took it (transport spec 4.4).
    fn spawn_pairing_expiry(self: &Arc<Self>, gen: u64, window: Duration) {
        let me = Arc::clone(self);
        tokio::spawn(async move {
            tokio::time::sleep(window).await;
            me.clear_pairing_if(gen).await;
        });
    }

    /// Route an inbound pairing connection to the open offer, or reject it when no
    /// offer is open or it has already been consumed (transport spec 4.4).
    async fn handle_pairing_incoming(&self, conn: Connection) -> anyhow::Result<()> {
        let delivery = {
            let mut guard = self.pairing.lock().await;
            match guard.take() {
                Some(PairingSlot {
                    gen,
                    state:
                        Pairing::Offered {
                            nonce,
                            expires_at,
                            deliver,
                        },
                }) if unix_now() <= expires_at => {
                    // Consume the offer, but keep a placeholder of the same
                    // generation so the driver's transition to Confirming succeeds
                    // and a second inbound connection still sees no open offer.
                    *guard = Some(PairingSlot {
                        gen,
                        state: Pairing::Dialing,
                    });
                    Some((deliver, nonce))
                }
                // Expired offer: leave the slot cleared. No open offer, a dial in
                // flight, or already confirming: put the state back and reject.
                Some(PairingSlot {
                    state: Pairing::Offered { .. },
                    ..
                }) => None,
                other => {
                    *guard = other;
                    None
                }
            }
        };
        match delivery {
            Some((deliver, expected_nonce)) => {
                let _ = deliver.send(PairConn {
                    conn,
                    expected_nonce,
                });
            }
            None => {
                conn.close(VarInt::from_u32(CLOSE_NO_OFFER), b"no open pairing offer");
            }
        }
        Ok(())
    }

    /// Close the endpoint, tearing down all connections.
    pub async fn shutdown(&self) {
        self.endpoint().close().await;
    }
}

/// Open the dialer's bidirectional stream on an established connection and wait
/// for the listener's admission verdict: a uni-stream ack means admitted, a close
/// carries the allowlist decision (transport spec 5.2, 5.3).
///
/// The listener refuses a peer by closing the connection the moment the
/// handshake completes, so a dialer that is slow to get here finds the connection
/// already closed and `open_bi` itself fails. That failure carries the same close
/// code as a refusal seen while waiting, so it goes through the same mapping:
/// the verdict a dialer reports must not depend on scheduling.
async fn establish(conn: &Connection) -> Result<(SendStream, RecvStream), ControlError> {
    let (send, recv) = conn.open_bi().await.map_err(map_conn_error)?;
    wait_for_accept(conn).await?;
    Ok((send, recv))
}

/// Wait for the listener's acceptance ack on a dedicated uni stream, or map a
/// rejection close to the allowlist verdict it carries.
async fn wait_for_accept(conn: &Connection) -> Result<(), ControlError> {
    tokio::select! {
        accepted = conn.accept_uni() => match accepted {
            Ok(mut ack) => {
                let mut byte = [0u8; 1];
                let _ = ack.read_exact(&mut byte).await;
                Ok(())
            }
            Err(e) => Err(map_conn_error(e)),
        },
        reason = conn.closed() => Err(map_conn_error(reason)),
    }
}

/// Persist a just-stamped last-seen time off the accept path, best effort.
///
/// Spawned rather than awaited: the stamp is already in the in-memory store (which
/// is what `trust.list` reads), so the write only has to survive a restart, and
/// `flush` is two fsyncs that must not run inside the handshake or hold the trust
/// lock while another peer is waiting to be admitted.
///
/// The connection has already passed the allowlist, so this is bookkeeping for the
/// Devices pane (transport spec 5.5), not part of the authentication decision. A
/// failed write is logged and dropped: refusing an admitted peer because a display
/// timestamp could not be persisted would turn a full disk into an outage.
fn persist_last_seen(trust: &Arc<Mutex<TrustStore>>) {
    let trust = Arc::clone(trust);
    tokio::spawn(async move {
        if let Err(e) = trust.lock().await.flush() {
            debug!(error = %e, "could not persist last-seen");
        }
    });
}

/// Whether the connection carries its data over a direct (IP) path rather than
/// the relay.
///
/// Derived from the live iroh paths, not the static relay config, so a genuinely
/// hole-punched connection reports `direct = true` even when a relay is
/// configured (transport spec 2.6, 6.3). See [`paths_are_direct`] for the rule.
fn conn_is_direct(conn: &Connection) -> bool {
    paths_are_direct(
        conn.paths()
            .iter()
            .map(|p| (p.is_selected(), p.remote_addr().is_ip())),
    )
}

/// The `direct` rule over one connection's open paths, each given as
/// `(is_selected, is_ip)`.
///
/// When one of the connection's own paths is selected, its kind is the answer.
/// iroh selects a single path per remote peer, shared across every connection to
/// that peer, so the selected path can sit on another, older connection (the
/// long-lived control link, or a tunnel still closing) with a different address
/// tuple. None of this connection's paths is selected then, and its data rides
/// whichever of its own open paths noq picks, so it is direct exactly when none
/// of them can be a relay path. A connection with no open path, or with a relay
/// path and no selection, reads `false` (the conservative, higher-exposure
/// reading). Reading only the selected flag reported a relay-free connection as
/// relayed whenever the selection lived on another connection.
fn paths_are_direct(paths: impl IntoIterator<Item = (bool, bool)>) -> bool {
    let mut any_open = false;
    let mut all_ip = true;
    for (selected, ip) in paths {
        if selected {
            return ip;
        }
        any_open = true;
        all_ip &= ip;
    }
    any_open && all_ip
}

/// The connection close inside a failed `Endpoint::connect`, if it carries one.
///
/// iroh finishes its own bookkeeping after the QUIC handshake, and a listener's
/// refusal can close the connection inside that window, so `connect` itself can
/// fail with the refusal's close. The verdict is read out of it like any other.
fn connection_error_of(e: ConnectError) -> Result<ConnectionError, ConnectError> {
    match e {
        ConnectError::Connection { source, .. }
        | ConnectError::Connecting {
            source: ConnectingError::ConnectionError { source, .. },
            ..
        } => Ok(source),
        other => Err(other),
    }
}

/// Map a failed `Endpoint::connect` to the control error it should surface.
fn map_connect_error(e: ConnectError) -> ControlError {
    match connection_error_of(e) {
        Ok(closed) => map_conn_error(closed),
        Err(other) => ControlError::new(Code::DialFailed, other.to_string()),
    }
}

/// Map a failed pairing `Endpoint::connect` to the error `pair.accept` reports,
/// the pairing twin of [`map_connect_error`].
fn map_pair_connect_error(e: ConnectError) -> ControlError {
    match connection_error_of(e) {
        Ok(closed) => map_pair_conn_error(closed),
        Err(other) => ControlError::new(Code::DialFailed, other.to_string()),
    }
}

/// Map a pairing connection's close to the error `pair.accept` reports. The
/// offerer closes with [`CLOSE_NO_OFFER`] when no offer can take this dial (none
/// open, expired, consumed, wrong nonce), which is `pairing_expired` however early
/// the dialer sees it; any other close is a failed dial.
fn map_pair_conn_error(e: ConnectionError) -> ControlError {
    if let ConnectionError::ApplicationClosed(app) = &e {
        if app.error_code == VarInt::from_u32(CLOSE_NO_OFFER) {
            return ControlError::new(Code::PairingExpired, "the offer is no longer open");
        }
    }
    ControlError::new(Code::DialFailed, e.to_string())
}

/// Open the pairing stream, present the ticket's nonce, and read the offerer's
/// gate byte (dialer side, transport spec 4.4).
///
/// A `NO`, a closed stream, or a [`CLOSE_NO_OFFER`] close at any point means the
/// offer was absent, expired, or already consumed, and all of them report
/// `pairing_expired`: an offerer that refuses quickly closes the connection right
/// after the handshake, so a slow dialer sees the refusal on `open_bi` or the
/// nonce write rather than on the gate read, and must not report it differently.
async fn present_nonce(
    conn: &Connection,
    nonce: &[u8; NONCE_LEN],
    expires_at: i64,
) -> Result<(SendStream, RecvStream), ControlError> {
    let (mut send, mut recv) = conn.open_bi().await.map_err(map_pair_conn_error)?;
    if let Err(e) = send.write_all(nonce).await {
        return Err(match conn.close_reason() {
            Some(closed) => map_pair_conn_error(closed),
            None => ControlError::new(Code::DialFailed, e.to_string()),
        });
    }
    let mut gate_byte = [0u8; 1];
    // Bound the gate read by the ticket's remaining life so an unresponsive
    // offerer cannot hang the dialer's `pair.accept` indefinitely.
    let gate_read = tokio::time::timeout(
        pair_stream_deadline(expires_at),
        recv.read_exact(&mut gate_byte),
    )
    .await;
    if !matches!(gate_read, Ok(Ok(_))) || gate_byte[0] != gate::OK {
        return Err(ControlError::new(
            Code::PairingExpired,
            "the offer is no longer open",
        ));
    }
    Ok((send, recv))
}

/// Map a QUIC connection-close error to the control error it should surface,
/// distinguishing a revoked peer from an unknown one by close code; any other
/// close is a failed dial.
fn map_conn_error(e: ConnectionError) -> ControlError {
    if let ConnectionError::ApplicationClosed(app) = &e {
        if app.error_code == VarInt::from_u32(CLOSE_PEER_REVOKED) {
            return ControlError::new(Code::PeerRevoked, "the listener revoked this peer");
        }
        if app.error_code == VarInt::from_u32(CLOSE_PEER_NOT_ALLOWED) {
            return ControlError::new(Code::PeerNotAllowed, "peer is not on the allowlist");
        }
    }
    ControlError::new(Code::DialFailed, e.to_string())
}

/// Run the symmetric confirm exchange over an established pairing connection.
///
/// Each side sends its human's decision, reads the peer's, and commits the peer
/// to its trust store only if both decisions are `CONFIRM` (transport spec 4.2).
///
/// The exchange then runs a second, one-byte ack round before either end closes.
/// That is not ceremony: closing a QUIC connection discards stream data the peer
/// received but has not yet read, so a side that closed the moment it held the
/// peer's decision could destroy its own decision in flight and leave trust
/// committed on one side only, with the two stores disagreeing about whether the
/// devices are paired. A side sends its ack only after it has read the peer's
/// decision, so waiting for the peer's ack before closing proves the peer already
/// has ours. Losing the ack itself is harmless (both decisions have crossed by
/// then), which is why that read is bounded rather than required.
#[allow(clippy::too_many_arguments)]
async fn run_confirm(
    trust: &Arc<Mutex<TrustStore>>,
    conn: Connection,
    mut send: SendStream,
    mut recv: RecvStream,
    confirm_rx: oneshot::Receiver<bool>,
    peer_id: &str,
    peer_role: &str,
    label: &str,
) -> PairOutcome {
    // A dropped confirm channel (session cleared) counts as a rejection.
    let decided = confirm_rx.await.unwrap_or(false);
    let byte = if decided {
        signal::CONFIRM
    } else {
        signal::REJECT
    };
    if send.write_all(&[byte]).await.is_err() {
        conn.close(VarInt::from_u32(0), b"pairing aborted");
        return PairOutcome::Mismatch;
    }

    let mut peer_byte = [0u8; 1];
    let peer_ok = recv.read_exact(&mut peer_byte).await.is_ok() && peer_byte[0] == signal::CONFIRM;

    // Acknowledge the peer's decision, then wait for its acknowledgement of ours
    // before letting the connection close (see this function's doc comment). The
    // send half is only finished here, after the ack, so the whole exchange is one
    // ordered stream.
    let _ = send.write_all(&[ack::RECEIVED]).await;
    let _ = send.finish();
    let mut peer_ack = [0u8; 1];
    let _ = tokio::time::timeout(PAIR_DRAIN, recv.read_exact(&mut peer_ack)).await;

    let outcome = if decided && peer_ok {
        match trust
            .lock()
            .await
            .add(peer_id, label, peer_role, PAIR_METHOD)
        {
            Ok(()) => PairOutcome::Trusted(peer_id.to_string()),
            Err(e) => {
                warn!(peer = %peer_id, error = %e, "trust store write failed during pairing");
                PairOutcome::Mismatch
            }
        }
    } else {
        PairOutcome::Mismatch
    };
    conn.close(VarInt::from_u32(0), b"pairing complete");
    outcome
}

/// The per-connection stream deadline for a pairing offer or ticket: the fixed
/// [`PAIR_STREAM_DEADLINE`] capped at the remaining life, so the wait never
/// outlives the window it belongs to (transport spec 4.4).
fn pair_stream_deadline(expires_at: i64) -> Duration {
    let remaining = Duration::from_secs((expires_at - unix_now()).max(0) as u64);
    PAIR_STREAM_DEADLINE.min(remaining)
}

/// Current time in whole Unix seconds.
fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// The largest HTTP request head the data-plane bridge will buffer before it
/// gives up looking for the header terminator. A well-formed orchestrator
/// request head is far smaller; the cap is a backstop against a peer that opens
/// a tunnel and streams headers without end.
const MAX_REQUEST_HEAD: usize = 64 * 1024;

/// Assemble the advertised [`NodeAddrWire`] from the endpoint's live discovered
/// address plus configured hints. Pure, so it is unit-testable without a running
/// endpoint (issue #374).
///
/// Relay: the live discovered relay wins; a configured custom relay is the
/// fallback while the endpoint has not yet learned its home relay. Direct
/// addresses: discovered routable IPs, then configured stable public addresses
/// (transport spec 6.4), then any non-wildcard bound socket, deduplicated in
/// that priority order. Unspecified addresses (`0.0.0.0` / `::`) are dropped:
/// they are the bind wildcard, not a routable hint, and advertising one is what
/// produced an unroutable pairing ticket on the outbound-only posture (#374).
fn assemble_node_addr(
    node_id: String,
    discovered_relay: Option<String>,
    configured_relay: Option<String>,
    discovered_ips: &[SocketAddr],
    public_addrs: &[SocketAddr],
    bound_sockets: &[SocketAddr],
) -> NodeAddrWire {
    let relay_url = discovered_relay.or(configured_relay);

    let mut direct_addresses: Vec<String> = Vec::new();
    for addr in discovered_ips
        .iter()
        .chain(public_addrs.iter())
        .chain(bound_sockets.iter())
    {
        if addr.ip().is_unspecified() {
            continue;
        }
        let addr = addr.to_string();
        if !direct_addresses.contains(&addr) {
            direct_addresses.push(addr);
        }
    }

    NodeAddrWire {
        node_id,
        relay_url,
        direct_addresses,
    }
}

/// The number of direct-address hints a pairing ticket carries when a relay is
/// present. The relay is the connectivity guarantee (first contact plus
/// hole-punching to the real direct path), so ticket direct addresses are an
/// optional fast-path hint, not required. Bounding them keeps the encoded ticket
/// small enough that its QR is sparse enough for a phone camera to decode; an
/// unbounded ticket on a host with many interfaces (VPN, container bridges, IPv6)
/// produced a QR too dense to scan (issue #381, follow-up to #374). With no relay
/// the direct addresses are the only way in and are not capped.
const MAX_TICKET_DIRECT_WITH_RELAY: usize = 3;

/// Whether an IP is link-local (IPv4 `169.254.0.0/16` or IPv6 `fe80::/10`), which
/// is never reachable by a peer and should not be advertised as a direct hint.
fn is_link_local(ip: &IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_link_local(),
        IpAddr::V6(v6) => (v6.segments()[0] & 0xffc0) == 0xfe80,
    }
}

/// A sort rank so the most useful direct addresses survive a cap: private IPv4
/// (a same-LAN phone's best bet) first, then public IPv4, then IPv6.
fn ticket_addr_rank(addr: &SocketAddr) -> u8 {
    match addr.ip() {
        IpAddr::V4(v4) if v4.is_private() => 0,
        IpAddr::V4(_) => 1,
        IpAddr::V6(_) => 2,
    }
}

/// Choose the direct-address hints a pairing ticket advertises.
///
/// Drops non-routable addresses (loopback, link-local, unspecified), dedupes, and
/// stably orders them by [`ticket_addr_rank`] so the most useful survive a cap.
/// When `has_relay` is true the list is capped to [`MAX_TICKET_DIRECT_WITH_RELAY`]
/// (the relay guarantees connectivity, so a sparse, scannable QR matters more than
/// a complete hint list); when false every routable direct is kept, since they are
/// the only way to reach this node. Pure, so it is unit-testable (issue #381).
fn ticket_direct_addresses(all: &[String], has_relay: bool) -> Vec<String> {
    let mut kept: Vec<SocketAddr> = Vec::new();
    for raw in all {
        let Ok(addr) = raw.parse::<SocketAddr>() else {
            continue;
        };
        let ip = addr.ip();
        // Drop unspecified and link-local (never reachable by a peer). Loopback is
        // kept: it is a harmless dead hint to a remote phone but is the only path
        // for a same-host peer (the integration tests, and a local dev setup).
        if ip.is_unspecified() || is_link_local(&ip) {
            continue;
        }
        if !kept.contains(&addr) {
            kept.push(addr);
        }
    }
    // Stable sort preserves the endpoint's own ordering within a rank.
    kept.sort_by_key(ticket_addr_rank);
    if has_relay && kept.len() > MAX_TICKET_DIRECT_WITH_RELAY {
        kept.truncate(MAX_TICKET_DIRECT_WITH_RELAY);
    }
    kept.iter().map(|a| a.to_string()).collect()
}

/// The HTTP request methods the data plane recognizes, each with its trailing
/// space so a prefix match cannot confuse `POST ` with a body that starts `POS`.
const HTTP_METHODS: [&[u8]; 9] = [
    b"GET ",
    b"PUT ",
    b"POST ",
    b"HEAD ",
    b"PATCH ",
    b"TRACE ",
    b"DELETE ",
    b"OPTIONS ",
    b"CONNECT ",
];

/// Classify a stream prefix as the start of an HTTP request.
///
/// `Some(true)` if `buf` begins with a known `METHOD ` token, `Some(false)` if it
/// cannot be one (so the stream is opaque and must pass through untouched), and
/// `None` if `buf` is still a viable partial prefix and more bytes are needed to
/// decide. Keeping the data plane opaque for non-HTTP bytes is what preserves the
/// raw byte round trip (issue #375); pure, so it is unit-testable.
fn http_method_prefix(buf: &[u8]) -> Option<bool> {
    if HTTP_METHODS.iter().any(|m| buf.starts_with(m)) {
        return Some(true);
    }
    if HTTP_METHODS.iter().any(|m| m.starts_with(buf)) {
        return None;
    }
    Some(false)
}

/// Read the start of a data-plane stream and, if it is an HTTP request, return
/// the request head with an authoritative `X-Sotto-Peer` stamped in, followed by
/// any body bytes already read. If the bytes are not HTTP (or no header
/// terminator arrives within [`MAX_REQUEST_HEAD`], or the stream ends first), the
/// bytes read so far are returned verbatim: the data plane stays opaque and the
/// caller forwards them unchanged, then copies the rest.
///
/// The returned buffer is exactly what the caller must write to the backend
/// before it starts the bidirectional copy of the remainder.
async fn read_and_stamp<R>(reader: &mut R, peer_id: &str) -> anyhow::Result<Vec<u8>>
where
    R: tokio::io::AsyncRead + Unpin,
{
    let mut buf: Vec<u8> = Vec::with_capacity(1024);
    let mut chunk = [0u8; 4096];
    loop {
        match http_method_prefix(&buf) {
            // Not an HTTP request: opaque passthrough, no stamping.
            Some(false) => return Ok(buf),
            // Definitely HTTP: stamp once the header terminator is in hand.
            Some(true) => {
                if let Some(idx) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                    let mut out = stamp_peer_header(&buf[..idx + 4], peer_id);
                    out.extend_from_slice(&buf[idx + 4..]);
                    return Ok(out);
                }
                if buf.len() > MAX_REQUEST_HEAD {
                    // HTTP-looking but no terminator within bound: forward as-is
                    // rather than buffer unbounded or drop the tunnel.
                    return Ok(buf);
                }
            }
            // Undecided (buf is still a viable method prefix): read more.
            None => {}
        }
        let n = reader.read(&mut chunk).await?;
        if n == 0 {
            // Stream ended before we could parse a head; forward what we have.
            return Ok(buf);
        }
        buf.extend_from_slice(&chunk[..n]);
    }
}

/// Rewrite an HTTP request head to carry an authoritative `X-Sotto-Peer` header.
///
/// `head` is the request head up to and including the terminating `\r\n\r\n`.
/// Any client-supplied `X-Sotto-Peer` is removed (so a trusted peer cannot spoof
/// another peer's identity) and the sidecar's value is inserted right after the
/// request line. Pure, so it is unit-testable (issue #375).
fn stamp_peer_header(head: &[u8], peer_id: &str) -> Vec<u8> {
    // HTTP request heads are ASCII; a lossy decode round-trips the header bytes.
    let text = String::from_utf8_lossy(head);
    let mut lines = text.split("\r\n");
    let request_line = lines.next().unwrap_or("");

    let mut out = String::with_capacity(head.len() + peer_id.len() + 20);
    out.push_str(request_line);
    out.push_str("\r\n");
    out.push_str("X-Sotto-Peer: ");
    out.push_str(peer_id);
    out.push_str("\r\n");
    for line in lines {
        if line.is_empty() {
            // The blank line that ends the header block; the terminator is added
            // once below.
            break;
        }
        if let Some((name, _)) = line.split_once(':') {
            if name.trim().eq_ignore_ascii_case("x-sotto-peer") {
                continue;
            }
        }
        out.push_str(line);
        out.push_str("\r\n");
    }
    out.push_str("\r\n");
    out.into_bytes()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::trust::TrustStore;
    use crate::DATA_ALPN;

    #[test]
    fn direct_follows_this_connections_selected_path() {
        // A selected IP path is direct, a selected relay path is not, whatever
        // else is open on the connection.
        assert!(paths_are_direct([(false, false), (true, true)]));
        assert!(!paths_are_direct([(true, false), (false, true)]));
    }

    #[test]
    fn direct_without_a_local_selection_reads_the_open_paths() {
        // iroh's selection is per peer, so it can live on another connection. A
        // connection with only IP paths then still carries its data directly
        // (the relay-disabled case the data-plane integration test exercises).
        assert!(paths_are_direct([(false, true)]));
        assert!(paths_are_direct([(false, true), (false, true)]));
        // With a relay path open and nothing selected here, the data may ride the
        // relay, so report the conservative reading.
        assert!(!paths_are_direct([(false, true), (false, false)]));
        assert!(!paths_are_direct([(false, false)]));
    }

    #[test]
    fn direct_with_no_open_path_is_false() {
        assert!(!paths_are_direct(std::iter::empty()));
    }

    /// Build a listener bound to ephemeral loopback, advertising `public_addrs`.
    async fn listener_with_public_addrs(public_addrs: Vec<SocketAddr>) -> Arc<Sidecar> {
        let dir = tempfile::tempdir().unwrap();
        let key = iroh::SecretKey::generate();
        let trust = Arc::new(Mutex::new(
            TrustStore::load(&dir.path().join("trust.json")).unwrap(),
        ));
        let config = Config::parse("[relay]\nmode = \"disabled\"\n").unwrap();
        let backend: SocketAddr = "127.0.0.1:9".parse().unwrap();
        let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
        Sidecar::build(
            Role::Listen,
            key,
            config,
            trust,
            backend,
            Some(bind),
            DATA_ALPN.to_vec(),
            public_addrs,
        )
        .await
        .unwrap()
    }

    /// The dialer-side verdict must not depend on how fast the dialer is. A
    /// listener refuses an unpaired peer by closing the connection right after the
    /// handshake, so a dialer that is slow to open its stream (a busy runtime, a
    /// loaded CI host) finds the connection already closed when it calls `open_bi`.
    /// That close still carries the allowlist verdict and must surface as
    /// `peer_not_allowed`, not `dial_failed` (the recurring
    /// `test_unpaired_dialer_is_rejected_with_no_acceptance` flake).
    #[tokio::test]
    async fn a_refusal_that_lands_before_open_bi_still_reports_the_verdict() {
        let listener = listener_with_public_addrs(Vec::new()).await;
        let dialer = listener_with_public_addrs(Vec::new()).await;
        tokio::spawn(Arc::clone(&listener).run_listener());

        // On a loaded host the refusal can land inside iroh's post-handshake step
        // and fail `connect` itself; that interleaving must yield the same verdict.
        let err = match dialer
            .endpoint()
            .connect(loopback_addr(&listener), DATA_ALPN)
            .await
        {
            Err(e) => map_connect_error(e),
            Ok(conn) => {
                // Let the listener's refusal arrive before the dialer opens its
                // stream: the slow-dialer interleaving, made deterministic.
                wait_until_closed(&conn).await;
                let Err(err) = establish(&conn).await else {
                    panic!("the refusal must fail the open");
                };
                err
            }
        };
        assert_eq!(err.code(), Code::PeerNotAllowed, "{err:?}");
        listener.shutdown().await;
        dialer.shutdown().await;
    }

    /// Wait until the listener's close reaches `conn`, bounded so a listener that
    /// never refuses fails the test instead of hanging it.
    async fn wait_until_closed(conn: &Connection) {
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while conn.close_reason().is_none() {
            assert!(
                std::time::Instant::now() < deadline,
                "the listener never closed the connection"
            );
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }

    /// The dial address of a test listener on loopback.
    fn loopback_addr(sidecar: &Sidecar) -> EndpointAddr {
        let mut addr = EndpointAddr::new(sidecar.endpoint().id());
        for bound in sidecar.endpoint().bound_sockets() {
            addr = addr.with_ip_addr(SocketAddr::new([127, 0, 0, 1].into(), bound.port()));
        }
        addr
    }

    /// Build a sidecar with `key`, relay disabled, bound to `bind`, admitting
    /// `trusted` (for a listener). The trust store lives in `dir`.
    #[cfg(target_os = "linux")]
    async fn sidecar_on(
        dir: &std::path::Path,
        key: iroh::SecretKey,
        bind: SocketAddr,
        trusted: Option<&str>,
    ) -> Arc<Sidecar> {
        let mut store = TrustStore::load(&dir.join("trust.json")).unwrap();
        if let Some(node_id) = trusted {
            store.add(node_id, "test", "dialer", "test-seed").unwrap();
        }
        let config = Config::parse("[relay]\nmode = \"disabled\"\n").unwrap();
        Sidecar::build(
            Role::Listen,
            key,
            config,
            Arc::new(Mutex::new(store)),
            "127.0.0.1:9".parse().unwrap(),
            Some(bind),
            DATA_ALPN.to_vec(),
            Vec::new(),
        )
        .await
        .unwrap()
    }

    /// The next `peer.connected` event's `direct` flag, bounded so a missing
    /// event fails the test instead of hanging it.
    #[cfg(target_os = "linux")]
    async fn next_peer_connected_direct(events: &mut broadcast::Receiver<String>) -> bool {
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        loop {
            let line = tokio::time::timeout_at(deadline, events.recv())
                .await
                .expect("no peer.connected event in time")
                .unwrap();
            let v: serde_json::Value = serde_json::from_str(&line).unwrap();
            if v["event"] == "peer.connected" {
                return v["data"]["direct"].as_bool().unwrap();
            }
        }
    }

    /// iroh selects one path per remote peer, shared across every connection to
    /// it. Two overlapping connections from one dialer identity on different
    /// local addresses (127.0.0.1, then 127.0.0.2) leave the listener's selection
    /// on the first connection's address tuple, so none of the second
    /// connection's own paths reads as selected. With the relay disabled every
    /// path is IP, so the second connection must still report `direct = true`
    /// (it read `false` when `direct` looked only at the selected flag). The two
    /// local addresses come from two endpoints sharing one secret key, which makes
    /// the differing tuple deterministic instead of waiting on NAT traversal.
    /// Linux only: the whole 127.0.0.0/8 range is loopback there, while macOS
    /// configures only 127.0.0.1 by default.
    #[cfg(target_os = "linux")]
    #[tokio::test]
    async fn a_second_connection_off_the_selected_tuple_still_reports_direct() {
        let dir = tempfile::tempdir().unwrap();
        let dialer_key = iroh::SecretKey::generate();
        let dialer_hex = node_id_hex(&dialer_key.public());

        let listener_dir = dir.path().join("listener");
        std::fs::create_dir(&listener_dir).unwrap();
        let listener = sidecar_on(
            &listener_dir,
            iroh::SecretKey::generate(),
            "127.0.0.1:0".parse().unwrap(),
            Some(&dialer_hex),
        )
        .await;
        let mut events = listener.subscribe_events();
        tokio::spawn(Arc::clone(&listener).run_listener());

        let mut dialers = Vec::new();
        let mut conns = Vec::new();
        for (i, bind) in ["127.0.0.1:0", "127.0.0.2:0"].iter().enumerate() {
            let dialer_dir = dir.path().join(format!("dialer-{i}"));
            std::fs::create_dir(&dialer_dir).unwrap();
            let dialer =
                sidecar_on(&dialer_dir, dialer_key.clone(), bind.parse().unwrap(), None).await;
            let conn = dialer
                .endpoint()
                .connect(loopback_addr(&listener), DATA_ALPN)
                .await
                .unwrap();
            // Admission (the ack the listener sends just before peer.connected).
            let streams = establish(&conn).await.unwrap();
            assert!(
                next_peer_connected_direct(&mut events).await,
                "connection {i} from 127.0.0.{} reported direct = false with the relay disabled",
                i + 1
            );
            // Keep the first connection open so it still holds the selection
            // when the second arrives.
            conns.push((conn, streams));
            dialers.push(dialer);
        }

        drop(conns);
        for dialer in dialers {
            dialer.shutdown().await;
        }
        listener.shutdown().await;
    }

    /// The pairing twin of the refusal race: an offerer with no open offer closes
    /// with `CLOSE_NO_OFFER` right after the handshake, and a dialer that only gets
    /// to `open_bi` afterwards must still report `pairing_expired`.
    #[tokio::test]
    async fn a_no_offer_close_that_lands_before_open_bi_is_pairing_expired() {
        let listener = listener_with_public_addrs(Vec::new()).await;
        let dialer = listener_with_public_addrs(Vec::new()).await;
        tokio::spawn(Arc::clone(&listener).run_listener());

        // As above, the close may instead fail `connect` itself on a loaded host.
        let err = match dialer
            .endpoint()
            .connect(loopback_addr(&listener), PAIR_ALPN)
            .await
        {
            Err(e) => map_pair_connect_error(e),
            Ok(conn) => {
                wait_until_closed(&conn).await;
                let far_future = i64::MAX / 2;
                let Err(err) = present_nonce(&conn, &[0u8; NONCE_LEN], far_future).await else {
                    panic!("a closed offer must fail the accept");
                };
                err
            }
        };
        assert_eq!(err.code(), Code::PairingExpired, "{err:?}");
        listener.shutdown().await;
        dialer.shutdown().await;
    }

    #[tokio::test]
    async fn node_info_advertises_configured_public_addr() {
        let public: SocketAddr = "203.0.113.7:4433".parse().unwrap();
        let sidecar = listener_with_public_addrs(vec![public]).await;
        let advertised = sidecar.node_info().node_addr.direct_addresses;
        assert!(
            advertised.contains(&public.to_string()),
            "configured public address must be advertised, got {advertised:?}"
        );
        sidecar.shutdown().await;
    }

    #[tokio::test]
    async fn pairing_ticket_carries_configured_public_addr() {
        // Criterion 1 also requires the configured address in the pairing ticket,
        // not only `node.info`. Both derive from `node_addr()`, so this pins it.
        let public: SocketAddr = "203.0.113.9:4433".parse().unwrap();
        let sidecar = listener_with_public_addrs(vec![public]).await;
        let offer = sidecar
            .pair_offer("phone".to_string(), Some(120))
            .await
            .unwrap();
        let ticket_str = offer["ticket"].as_str().unwrap();
        let ticket = crate::pair::Ticket::decode(ticket_str).unwrap();
        assert!(
            ticket.direct_addresses.contains(&public.to_string()),
            "pairing ticket must carry the configured public address, got {:?}",
            ticket.direct_addresses
        );
        sidecar.shutdown().await;
    }

    #[tokio::test]
    async fn node_addr_drops_wildcard_and_keeps_bound() {
        // No wildcard/unspecified address is ever advertised (issue #374), and
        // every non-wildcard bound socket is.
        let sidecar = listener_with_public_addrs(Vec::new()).await;
        let advertised = sidecar.node_info().node_addr.direct_addresses;
        for entry in &advertised {
            let addr: SocketAddr = entry.parse().unwrap();
            assert!(
                !addr.ip().is_unspecified(),
                "advertised an unspecified address: {entry}"
            );
        }
        for bound in sidecar.endpoint().bound_sockets() {
            if !bound.ip().is_unspecified() {
                assert!(
                    advertised.contains(&bound.to_string()),
                    "non-wildcard bound socket {bound} missing from {advertised:?}"
                );
            }
        }
        sidecar.shutdown().await;
    }

    #[test]
    fn assemble_node_addr_prefers_live_relay_over_config() {
        let addr = assemble_node_addr(
            "abc".into(),
            Some("https://live.relay/".into()),
            Some("https://configured.relay/".into()),
            &[],
            &[],
            &[],
        );
        assert_eq!(addr.relay_url.as_deref(), Some("https://live.relay/"));
    }

    #[test]
    fn assemble_node_addr_falls_back_to_configured_relay() {
        let addr = assemble_node_addr(
            "abc".into(),
            None,
            Some("https://configured.relay/".into()),
            &[],
            &[],
            &[],
        );
        assert_eq!(addr.relay_url.as_deref(), Some("https://configured.relay/"));
    }

    #[test]
    fn assemble_node_addr_drops_wildcard_dedupes_and_keeps_routable() {
        let wildcard: SocketAddr = "0.0.0.0:60900".parse().unwrap();
        let v6_wildcard: SocketAddr = "[::]:60900".parse().unwrap();
        let lan: SocketAddr = "192.168.50.30:60900".parse().unwrap();
        let public: SocketAddr = "203.0.113.7:4433".parse().unwrap();
        let addr = assemble_node_addr(
            "abc".into(),
            None,
            None,
            &[lan, wildcard],              // discovered: one routable, one wildcard
            &[public],                     // configured public
            &[wildcard, v6_wildcard, lan], // bound: wildcards + a duplicate of lan
        );
        assert_eq!(
            addr.direct_addresses,
            vec![lan.to_string(), public.to_string()],
            "must drop wildcards, dedupe, and keep routable addresses in priority order"
        );
    }

    #[test]
    fn ticket_addresses_capped_when_relay_present() {
        // A host with many interfaces (the real case that made the QR unscannable):
        // VPN, container bridges, LAN, public, IPv6. With a relay these are optional
        // hints, so the ticket keeps only the top few and stays QR-sparse (#381).
        let all: Vec<String> = [
            "10.8.0.2:1000",         // private (VPN)
            "192.168.50.20:1000",    // private (real LAN)
            "192.168.60.3:1000",     // private (container bridge)
            "212.104.215.51:1000",   // public
            "[2600:8801:cb01::1]:1", // IPv6 GUA
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let out = ticket_direct_addresses(&all, true);
        assert_eq!(
            out.len(),
            MAX_TICKET_DIRECT_WITH_RELAY,
            "capped when a relay is present"
        );
        // Private IPv4 rank first, so the three kept are the private ones (LAN survives).
        assert!(
            out.contains(&"192.168.50.20:1000".to_string()),
            "the real LAN must survive the cap"
        );
        assert!(
            !out.iter().any(|a| a.contains("212.104")),
            "public IPv4 ranks after private and is dropped at cap 3"
        );
        assert!(
            !out.iter().any(|a| a.contains("2600")),
            "IPv6 ranks last and is dropped at cap 3"
        );
    }

    #[test]
    fn ticket_addresses_uncapped_without_relay() {
        // No relay: the directs are the only way in, so every routable one is kept.
        let all: Vec<String> = [
            "192.168.50.20:1000",
            "192.168.60.3:1000",
            "212.104.215.51:1000",
            "[2600:8801:cb01::1]:1",
            "10.8.0.2:1000",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let out = ticket_direct_addresses(&all, false);
        assert_eq!(
            out.len(),
            5,
            "nothing is capped without a relay to fall back on"
        );
    }

    #[test]
    fn ticket_addresses_drop_junk_and_dedupe() {
        let all: Vec<String> = [
            "169.254.1.2:1000",   // link-local v4 (dropped)
            "[fe80::1]:1000",     // link-local v6 (dropped)
            "0.0.0.0:1000",       // unspecified (dropped)
            "127.0.0.1:1000",     // loopback (kept: same-host path)
            "192.168.50.20:1000", // routable
            "192.168.50.20:1000", // duplicate
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let out = ticket_direct_addresses(&all, false);
        // Private IPv4 ranks before loopback (rank 1); the duplicate collapses.
        assert_eq!(
            out,
            vec![
                "192.168.50.20:1000".to_string(),
                "127.0.0.1:1000".to_string()
            ],
            "drop link-local/unspecified, keep loopback, dedupe"
        );
    }

    #[test]
    fn stamp_peer_header_inserts_after_request_line() {
        let head = b"GET /v1/chats HTTP/1.1\r\nHost: x\r\nAccept: */*\r\n\r\n";
        let out = String::from_utf8(stamp_peer_header(head, "peerhex")).unwrap();
        assert_eq!(
            out,
            "GET /v1/chats HTTP/1.1\r\nX-Sotto-Peer: peerhex\r\nHost: x\r\nAccept: */*\r\n\r\n"
        );
    }

    #[test]
    fn stamp_peer_header_strips_client_supplied_copy() {
        // A client-supplied X-Sotto-Peer (any case) is removed so it cannot spoof
        // another peer's identity; only the sidecar's value survives.
        let head =
            b"POST /v1/chat/completions HTTP/1.1\r\nx-sotto-peer: spoofed\r\nHost: x\r\n\r\n";
        let out = String::from_utf8(stamp_peer_header(head, "realpeer")).unwrap();
        assert!(out.contains("X-Sotto-Peer: realpeer\r\n"));
        assert!(!out.to_lowercase().contains("spoofed"));
        assert_eq!(out.to_lowercase().matches("x-sotto-peer:").count(), 1);
    }

    #[test]
    fn http_method_prefix_classifies() {
        assert_eq!(http_method_prefix(b"GET / HTTP/1.1"), Some(true));
        assert_eq!(http_method_prefix(b"POST /x"), Some(true));
        // A viable partial prefix is undecided until more bytes arrive.
        assert_eq!(http_method_prefix(b"PO"), None);
        assert_eq!(http_method_prefix(b""), None);
        // Non-HTTP (lowercase, or not a method) is decided immediately.
        assert_eq!(http_method_prefix(b"ping over the link"), Some(false));
        assert_eq!(http_method_prefix(b"\x00\x01binary"), Some(false));
    }

    #[tokio::test]
    async fn read_and_stamp_stamps_http_and_keeps_body() {
        use std::io::Cursor;
        let mut stream = Cursor::new(b"GET / HTTP/1.1\r\nHost: x\r\n\r\nBODYBYTES".to_vec());
        let out = read_and_stamp(&mut stream, "peerhex").await.unwrap();
        assert_eq!(
            out,
            b"GET / HTTP/1.1\r\nX-Sotto-Peer: peerhex\r\nHost: x\r\n\r\nBODYBYTES"
        );
    }

    #[tokio::test]
    async fn read_and_stamp_passes_non_http_through_untouched() {
        // The opaque byte round trip the loopback tests exercise: raw bytes are
        // returned verbatim, never stamped (issue #375 regression guard).
        use std::io::Cursor;
        let raw = b"ping over the private link\n";
        let mut stream = Cursor::new(raw.to_vec());
        let out = read_and_stamp(&mut stream, "peerhex").await.unwrap();
        assert_eq!(out, raw);
    }
}
