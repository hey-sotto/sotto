// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Resolving runtime launch settings from CLI flags or their `SOTTO_*` env vars.
//!
//! `clap` merges a flag with its `SOTTO_*` environment fallback before the binary
//! sees it (an explicit flag wins over the env var), so the inputs here are
//! already post-merge. This module turns those raw optional values into the
//! concrete settings the endpoint needs, applying the defaults and the
//! empty-string-means-unset rule documented in config-and-secrets.md section 4.

use std::net::{SocketAddr, ToSocketAddrs};
use std::path::PathBuf;

use anyhow::{Context, Result};
use tracing::warn;

use crate::config::{Config, RelayMode};
use crate::DATA_ALPN;

/// Raw optional inputs as resolved by `clap` (a flag value, its `SOTTO_*` env
/// fallback, or none). An empty string is treated as unset.
#[derive(Debug, Default, Clone)]
pub struct LaunchInputs {
    /// Directory holding sidecar state; supplies the key and trust defaults.
    pub state_dir: PathBuf,
    /// Override for the secret key path.
    pub key_file: Option<PathBuf>,
    /// Override for the trust store path.
    pub trust_store: Option<PathBuf>,
    /// Override for the data-plane ALPN.
    pub alpn: Option<String>,
    /// UDP bind port as text (so an empty env var is not a parse error).
    pub bind_port: Option<String>,
    /// Comma-separated `host:port` public addresses to advertise for the
    /// directly-reachable posture (transport spec 6.4). Empty or unset advertises
    /// only discovered local addresses.
    pub public_addrs: Option<String>,
}

/// Concrete launch settings derived from [`LaunchInputs`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaunchConfig {
    /// Resolved secret key path.
    pub key_file: PathBuf,
    /// Resolved trust store path.
    pub trust_file: PathBuf,
    /// Resolved data-plane ALPN bytes.
    pub alpn: Vec<u8>,
    /// Explicit bind address, or `None` for an ephemeral port.
    pub bind_addr: Option<SocketAddr>,
    /// Stable public addresses to advertise for the directly-reachable posture
    /// (transport spec 6.4), resolved to socket addresses. Empty by default.
    pub public_addrs: Vec<SocketAddr>,
}

impl LaunchInputs {
    /// Resolve the raw inputs into concrete launch settings.
    ///
    /// The key and trust files default into `state_dir` (`node.key` and
    /// `trust.json`) unless overridden. The ALPN defaults to [`DATA_ALPN`]. The
    /// bind port defaults to ephemeral; `0` is also ephemeral.
    ///
    /// Returns:
    ///     The resolved [`LaunchConfig`].
    ///
    /// # Errors
    ///
    /// Returns an error if a non-empty bind port is not a valid port number.
    pub fn resolve(self) -> Result<LaunchConfig> {
        let key_file = self
            .key_file
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or_else(|| self.state_dir.join("node.key"));
        let trust_file = self
            .trust_store
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or_else(|| self.state_dir.join("trust.json"));
        let alpn = self
            .alpn
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(|s| s.as_bytes().to_vec())
            .unwrap_or_else(|| DATA_ALPN.to_vec());
        let bind_addr = match self
            .bind_port
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            Some(s) => {
                let port: u16 = s.parse().with_context(|| {
                    format!("SOTTO_IROH_BIND_PORT must be a port number, got {s:?}")
                })?;
                (port != 0).then(|| SocketAddr::from(([0, 0, 0, 0], port)))
            }
            None => None,
        };
        let public_addrs = parse_public_addrs(self.public_addrs.as_deref())?;
        Ok(LaunchConfig {
            key_file,
            trust_file,
            alpn,
            bind_addr,
            public_addrs,
        })
    }
}

/// Parse the comma-separated `SOTTO_IROH_PUBLIC_ADDRS` list into socket addresses.
///
/// Each entry is trimmed and an empty entry is skipped, so a trailing comma or an
/// empty value yields no addresses. An IP literal resolves without a DNS query; a
/// dynamic-DNS `host:port` is resolved to its current address at launch (transport
/// spec 6.4). Duplicates are dropped so an address is advertised once.
///
/// # Errors
///
/// Returns an error if an entry is not a resolvable `host:port`.
fn parse_public_addrs(raw: Option<&str>) -> Result<Vec<SocketAddr>> {
    let Some(raw) = raw else {
        return Ok(Vec::new());
    };
    let mut resolved: Vec<SocketAddr> = Vec::new();
    for entry in raw.split(',') {
        let entry = entry.trim();
        if entry.is_empty() {
            continue;
        }
        let addrs = entry.to_socket_addrs().with_context(|| {
            format!("SOTTO_IROH_PUBLIC_ADDRS entry must be host:port, got {entry:?}")
        })?;
        for addr in addrs {
            if !resolved.contains(&addr) {
                resolved.push(addr);
            }
        }
    }
    Ok(resolved)
}

/// Apply a relay URL override: a non-empty value selects a self-hosted relay,
/// overriding the file's relay policy (config-and-secrets.md section 4). Empty or
/// absent leaves `config` untouched.
///
/// An explicit `relay.mode = "disabled"` is a deliberate "zero third parties"
/// posture (transport spec 6.4), so an env-supplied relay URL does not silently
/// re-insert a relay against that intent: the override is refused and a warning is
/// logged. To use a relay, drop `disabled` from the config file.
pub fn apply_relay_override(config: &mut Config, relay_url: Option<&str>) {
    if let Some(url) = relay_url.map(str::trim).filter(|s| !s.is_empty()) {
        if config.relay.mode == RelayMode::Disabled {
            warn!(
                relay_url = url,
                "ignoring relay URL override: relay.mode is \"disabled\" in the config; \
                 remove it to enable a relay"
            );
            return;
        }
        config.relay.mode = RelayMode::Custom;
        config.relay.url = Some(url.to_string());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    fn inputs(state_dir: &str) -> LaunchInputs {
        LaunchInputs {
            state_dir: PathBuf::from(state_dir),
            ..Default::default()
        }
    }

    #[test]
    fn defaults_derive_from_state_dir() {
        let resolved = inputs("/var/lib/sotto").resolve().unwrap();
        assert_eq!(resolved.key_file, Path::new("/var/lib/sotto/node.key"));
        assert_eq!(resolved.trust_file, Path::new("/var/lib/sotto/trust.json"));
        assert_eq!(resolved.alpn, DATA_ALPN.to_vec());
        assert_eq!(resolved.bind_addr, None);
        assert!(resolved.public_addrs.is_empty());
    }

    #[test]
    fn explicit_values_override_defaults() {
        let resolved = LaunchInputs {
            state_dir: PathBuf::from("/state"),
            key_file: Some(PathBuf::from("/secrets/id.key")),
            trust_store: Some(PathBuf::from("/config/peers.json")),
            alpn: Some("sotto/data/2".to_string()),
            bind_port: Some("4433".to_string()),
            public_addrs: None,
        }
        .resolve()
        .unwrap();
        assert_eq!(resolved.key_file, Path::new("/secrets/id.key"));
        assert_eq!(resolved.trust_file, Path::new("/config/peers.json"));
        assert_eq!(resolved.alpn, b"sotto/data/2".to_vec());
        assert_eq!(
            resolved.bind_addr,
            Some("0.0.0.0:4433".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn empty_strings_are_treated_as_unset() {
        let resolved = LaunchInputs {
            state_dir: PathBuf::from("/state"),
            key_file: Some(PathBuf::new()),
            trust_store: Some(PathBuf::new()),
            alpn: Some("   ".to_string()),
            bind_port: Some("".to_string()),
            public_addrs: Some("  ".to_string()),
        }
        .resolve()
        .unwrap();
        assert_eq!(resolved.key_file, Path::new("/state/node.key"));
        assert_eq!(resolved.trust_file, Path::new("/state/trust.json"));
        assert_eq!(resolved.alpn, DATA_ALPN.to_vec());
        assert_eq!(resolved.bind_addr, None);
        assert!(resolved.public_addrs.is_empty());
    }

    #[test]
    fn bind_port_zero_is_ephemeral() {
        let mut input = inputs("/state");
        input.bind_port = Some("0".to_string());
        assert_eq!(input.resolve().unwrap().bind_addr, None);
    }

    #[test]
    fn bind_port_is_trimmed_before_parsing() {
        let mut input = inputs("/state");
        input.bind_port = Some("  443 ".to_string());
        assert_eq!(
            input.resolve().unwrap().bind_addr,
            Some("0.0.0.0:443".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn non_numeric_bind_port_is_an_error() {
        let mut input = inputs("/state");
        input.bind_port = Some("https".to_string());
        let err = input.resolve().unwrap_err();
        assert!(err.to_string().contains("SOTTO_IROH_BIND_PORT"));
    }

    #[test]
    fn public_addrs_absent_is_empty() {
        assert!(inputs("/state").resolve().unwrap().public_addrs.is_empty());
    }

    #[test]
    fn public_addrs_parses_comma_separated_and_trims() {
        let mut input = inputs("/state");
        input.public_addrs = Some(" 203.0.113.5:4433 , 198.51.100.2:5000 ,".to_string());
        let resolved = input.resolve().unwrap();
        assert_eq!(
            resolved.public_addrs,
            vec![
                "203.0.113.5:4433".parse::<SocketAddr>().unwrap(),
                "198.51.100.2:5000".parse::<SocketAddr>().unwrap(),
            ]
        );
    }

    #[test]
    fn public_addrs_drops_duplicates() {
        let mut input = inputs("/state");
        input.public_addrs = Some("203.0.113.5:4433,203.0.113.5:4433".to_string());
        assert_eq!(
            input.resolve().unwrap().public_addrs,
            vec!["203.0.113.5:4433".parse::<SocketAddr>().unwrap()]
        );
    }

    #[test]
    fn malformed_public_addr_is_an_error() {
        let mut input = inputs("/state");
        input.public_addrs = Some("not-a-socket-addr".to_string());
        let err = input.resolve().unwrap_err();
        assert!(err.to_string().contains("SOTTO_IROH_PUBLIC_ADDRS"));
    }

    #[test]
    fn relay_override_sets_custom_relay() {
        let mut config = Config::default();
        apply_relay_override(&mut config, Some("https://relay.example"));
        assert_eq!(config.relay.mode, RelayMode::Custom);
        assert_eq!(config.relay.url.as_deref(), Some("https://relay.example"));
    }

    #[test]
    fn relay_override_does_not_re_enable_a_disabled_relay() {
        let mut config = Config::default();
        config.relay.mode = RelayMode::Disabled;
        apply_relay_override(&mut config, Some("https://relay.example"));
        // An explicit "disabled" posture must survive an env-supplied relay URL.
        assert_eq!(config.relay.mode, RelayMode::Disabled);
        assert_eq!(config.relay.url, None);
    }

    #[test]
    fn empty_or_absent_relay_leaves_config_untouched() {
        let mut config = Config::default();
        apply_relay_override(&mut config, Some("  "));
        apply_relay_override(&mut config, None);
        assert_eq!(config.relay.mode, RelayMode::Default);
        assert_eq!(config.relay.url, None);
    }
}
