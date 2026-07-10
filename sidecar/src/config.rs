// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! Sidecar configuration: relay policy and connection tuning.
//!
//! Parsed from the optional `--config` TOML file. Every field has a default so
//! an absent file yields a working configuration. See docs/specs/transport.md
//! sections 6.2 and 10.

use std::path::Path;

use anyhow::{Context, Result};
use serde::Deserialize;

/// Top-level sidecar configuration.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Config {
    /// Relay rendezvous and ciphertext-forwarding policy.
    pub relay: RelayConfig,
    /// Connection establishment tuning.
    pub connect: ConnectConfig,
}

/// Relay policy. The Mac always dials out to the relay; it never accepts an
/// unsolicited inbound connection, so the no-public-endpoint invariant holds.
#[derive(Debug, Clone, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct RelayConfig {
    /// `default`, `custom`, or `disabled`.
    pub mode: RelayMode,
    /// Required when `mode = "custom"`: the self-hostable relay URL.
    pub url: Option<String>,
}

impl Default for RelayConfig {
    fn default() -> Self {
        Self {
            mode: RelayMode::Default,
            url: None,
        }
    }
}

/// Relay selection mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RelayMode {
    /// The bundled default relay map (zero-config starting point).
    Default,
    /// A self-hosted relay named by `url`.
    Custom,
    /// Direct-only; off-LAN reachability is then not guaranteed.
    Disabled,
}

/// Connection establishment tuning.
#[derive(Debug, Clone, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct ConnectConfig {
    /// Dial deadline in milliseconds.
    pub dial_timeout_ms: u64,
    /// Attempt and keep a direct (hole-punched) path when available.
    pub prefer_direct: bool,
    /// Longest the listener waits, in milliseconds, for a freshly accepted app-control
    /// connection to open its message stream before dropping it, so a peer that connects
    /// on the control ALPN but never speaks cannot wedge the accept task. A real phone
    /// opens the stream immediately with its `caps.report` (tools.md section 4.3), so this
    /// clears in milliseconds on the happy path.
    pub ctrl_stream_deadline_ms: u64,
}

impl Default for ConnectConfig {
    fn default() -> Self {
        Self {
            dial_timeout_ms: 10_000,
            prefer_direct: true,
            ctrl_stream_deadline_ms: 10_000,
        }
    }
}

impl Config {
    /// Load configuration from a TOML file, validating cross-field rules.
    pub fn load(path: &Path) -> Result<Self> {
        let text =
            std::fs::read_to_string(path).with_context(|| format!("reading {}", path.display()))?;
        Self::parse(&text)
    }

    /// Parse and validate configuration from a TOML string.
    pub fn parse(text: &str) -> Result<Self> {
        let config: Config = toml::from_str(text).context("parsing sidecar config TOML")?;
        config.validate()?;
        Ok(config)
    }

    fn validate(&self) -> Result<()> {
        if self.relay.mode == RelayMode::Custom && self.relay.url.is_none() {
            anyhow::bail!("relay.url is required when relay.mode = \"custom\"");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_config_uses_defaults() {
        let config = Config::parse("").unwrap();
        assert_eq!(config.relay.mode, RelayMode::Default);
        assert_eq!(config.connect.dial_timeout_ms, 10_000);
        assert!(config.connect.prefer_direct);
        assert_eq!(config.connect.ctrl_stream_deadline_ms, 10_000);
    }

    #[test]
    fn control_stream_deadline_is_tunable() {
        let config = Config::parse("[connect]\nctrl_stream_deadline_ms = 250\n").unwrap();
        assert_eq!(config.connect.ctrl_stream_deadline_ms, 250);
    }

    #[test]
    fn custom_relay_requires_url() {
        let err = Config::parse("[relay]\nmode = \"custom\"\n").unwrap_err();
        assert!(err.to_string().contains("relay.url is required"));
    }

    #[test]
    fn custom_relay_with_url_parses() {
        let config = Config::parse(
            "[relay]\nmode = \"custom\"\nurl = \"https://relay.sotto.example\"\n\
             [connect]\ndial_timeout_ms = 5000\nprefer_direct = false\n",
        )
        .unwrap();
        assert_eq!(config.relay.mode, RelayMode::Custom);
        assert_eq!(
            config.relay.url.as_deref(),
            Some("https://relay.sotto.example")
        );
        assert_eq!(config.connect.dial_timeout_ms, 5000);
        assert!(!config.connect.prefer_direct);
    }

    #[test]
    fn disabled_relay_parses() {
        let config = Config::parse("[relay]\nmode = \"disabled\"\n").unwrap();
        assert_eq!(config.relay.mode, RelayMode::Disabled);
    }

    #[test]
    fn unknown_keys_are_rejected() {
        assert!(Config::parse("[relay]\nbogus = 1\n").is_err());
    }
}
