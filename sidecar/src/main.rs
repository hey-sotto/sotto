// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! `sotto-sidecar`: the SOTTO iroh transport daemon.
//!
//! One binary with a subcommand selecting role. It owns one iroh endpoint and
//! the node identity, and exposes a local control socket. See
//! docs/specs/transport.md for the full contract.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use tokio::sync::Mutex;
use tracing::info;

use sotto_sidecar::config::Config;
use sotto_sidecar::control;
use sotto_sidecar::identity::load_or_create_secret_key;
use sotto_sidecar::launch::{apply_relay_override, LaunchInputs};
use sotto_sidecar::node::{Role, Sidecar};
use sotto_sidecar::trust::TrustStore;

/// The SOTTO iroh transport sidecar.
#[derive(Debug, Parser)]
#[command(name = "sotto-sidecar", version)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Listen for authenticated peers and bridge them to the backend (home node).
    Listen(RunArgs),
    /// Dial a trusted peer by NodeId (client node).
    Dial(RunArgs),
}

/// Shared arguments for both roles.
///
/// Every flag falls back to its `SOTTO_*` environment variable (the cross-process
/// config contract in docs/specs/config-and-secrets.md section 4); an explicit
/// flag overrides the environment.
#[derive(Debug, clap::Args)]
struct RunArgs {
    /// Path to the local control socket the orchestrator and apps connect to.
    #[arg(long, env = "SOTTO_SIDECAR_SOCKET")]
    socket: PathBuf,
    /// Directory holding sidecar state; the secret key and trust store default to
    /// `node.key` and `trust.json` within it unless overridden below.
    #[arg(long, env = "SOTTO_SIDECAR_STATE_DIR")]
    state_dir: PathBuf,
    /// Secret key path (default `<state_dir>/node.key`).
    #[arg(long, env = "SOTTO_IROH_SECRET_KEY_FILE")]
    key_file: Option<PathBuf>,
    /// Trust store path (default `<state_dir>/trust.json`).
    #[arg(long, env = "SOTTO_TRUST_STORE")]
    trust_store: Option<PathBuf>,
    /// Data-plane ALPN both peers must match (default `sotto/data/1`).
    #[arg(long, env = "SOTTO_IROH_ALPN")]
    alpn: Option<String>,
    /// Self-hosted relay URL; empty or unset selects the bundled default relay.
    #[arg(long, env = "SOTTO_IROH_RELAY_URL")]
    relay_url: Option<String>,
    /// UDP bind port; 0 or unset picks an ephemeral port.
    #[arg(long, env = "SOTTO_IROH_BIND_PORT")]
    bind_port: Option<String>,
    /// Comma-separated `host:port` public addresses to advertise for the
    /// directly-reachable posture (transport spec 6.4); empty keeps the default
    /// outbound-only posture.
    #[arg(long, env = "SOTTO_IROH_PUBLIC_ADDRS")]
    public_addrs: Option<String>,
    /// Optional TOML configuration file (relay mode and connection tuning).
    #[arg(long, env = "SOTTO_SIDECAR_CONFIG")]
    config: Option<PathBuf>,
    /// TCP backend the listener bridges accepted tunnels to.
    #[arg(long, env = "SOTTO_SIDECAR_BACKEND", default_value = "127.0.0.1:8000")]
    backend: SocketAddr,
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .init();

    let cli = Cli::parse();
    let (role, args) = match cli.command {
        Command::Listen(args) => (Role::Listen, args),
        Command::Dial(args) => (Role::Dial, args),
    };

    let mut config = match args.config.as_deref().filter(|p| !p.as_os_str().is_empty()) {
        Some(path) => Config::load(path)?,
        None => Config::default(),
    };
    apply_relay_override(&mut config, args.relay_url.as_deref());

    let resolved = LaunchInputs {
        state_dir: args.state_dir,
        key_file: args.key_file,
        trust_store: args.trust_store,
        alpn: args.alpn,
        bind_port: args.bind_port,
        public_addrs: args.public_addrs,
    }
    .resolve()?;

    let secret_key = load_or_create_secret_key(&resolved.key_file)?;
    let trust = Arc::new(Mutex::new(TrustStore::load(&resolved.trust_file)?));

    let sidecar = Sidecar::build(
        role,
        secret_key,
        config,
        trust,
        args.backend,
        resolved.bind_addr,
        resolved.alpn,
        resolved.public_addrs,
    )
    .await
    .context("building iroh endpoint")?;

    info!(
        role = role.as_str(),
        node_id = %sidecar.node_id(),
        "sidecar started"
    );
    println!("node_id {}", sidecar.node_id());

    if role == Role::Listen {
        let listener = Arc::clone(&sidecar);
        tokio::spawn(listener.run_listener());
    }

    control::serve(args.socket, sidecar).await
}
