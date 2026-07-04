// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! NDJSON control-protocol wire types.
//!
//! One JSON object per line, UTF-8, `\n` terminated. Requests carry an `id` the
//! server echoes verbatim; responses correlate by `id`; events are unsolicited
//! and carry no `id`. See docs/specs/transport.md sections 2.2 and 2.3.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::error::ControlError;

/// Protocol version negotiated in `hello` (transport spec section 10).
pub const PROTOCOL_VERSION: u32 = 1;

/// A single control request line.
#[derive(Debug, Clone, Deserialize)]
pub struct Request {
    /// Client-chosen correlation id, unique per in-flight request.
    pub id: String,
    /// Method name.
    pub method: String,
    /// Method params; unknown fields are ignored by handlers.
    #[serde(default)]
    pub params: Value,
}

/// Serialize a successful response line for `id` with `result`.
pub fn ok_line(id: &str, result: Value) -> String {
    let mut s = json!({"id": id, "ok": true, "result": result}).to_string();
    s.push('\n');
    s
}

/// Serialize an error response line for `id` from a [`ControlError`].
pub fn err_line(id: &str, error: &ControlError) -> String {
    let mut s = json!({
        "id": id,
        "ok": false,
        "error": {"code": error.code().as_str(), "message": error.message()},
    })
    .to_string();
    s.push('\n');
    s
}

/// Serialize an unsolicited event line.
pub fn event_line(event: &str, data: Value) -> String {
    let mut s = json!({"event": event, "data": data}).to_string();
    s.push('\n');
    s
}

/// Result payload for `hello` (transport spec 2.5).
#[derive(Debug, Clone, Serialize)]
pub struct HelloResult {
    /// The single protocol version both sides will use.
    pub protocol_version: u32,
    /// This sidecar's role: `listen` or `dial`.
    pub role: String,
    /// This sidecar's own NodeId, lowercase hex.
    pub node_id: String,
    /// The sidecar binary version.
    pub sidecar_version: String,
    /// Non-zero only for the Android in-process loopback TCP case.
    pub tcp_port: u16,
}

/// Result payload for `node.info` (transport spec 2.7).
#[derive(Debug, Clone, Serialize)]
pub struct NodeInfoResult {
    /// This node's NodeId, lowercase hex.
    pub node_id: String,
    /// This node's reachable address (NodeId plus hints).
    pub node_addr: NodeAddrWire,
}

/// Wire form of a NodeAddr: the NodeId plus reachability hints.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeAddrWire {
    /// The NodeId, lowercase hex.
    pub node_id: String,
    /// The relay URL, if a relay is configured.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub relay_url: Option<String>,
    /// Known direct socket addresses (hints, not requirements).
    #[serde(default)]
    pub direct_addresses: Vec<String>,
}

/// Result payload for `status` (transport spec 2.6).
#[derive(Debug, Clone, Serialize)]
pub struct StatusResult {
    /// Whether the iroh endpoint is bound to at least one local socket.
    pub bound: bool,
    /// Whether the endpoint currently holds a connection to a home relay. False
    /// when no relay is configured or none is connected yet (transport spec 2.6).
    pub relay_connected: bool,
    /// Number of trusted (non-revoked) peers.
    pub trusted_peers: usize,
    /// Number of currently active tunnels.
    pub active_tunnels: usize,
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::Code;

    fn parse(line: &str) -> Value {
        assert!(line.ends_with('\n'), "lines must be newline terminated");
        serde_json::from_str(line.trim_end()).unwrap()
    }

    #[test]
    fn request_parses_with_default_params() {
        let req: Request = serde_json::from_str(r#"{"id":"1","method":"status"}"#).unwrap();
        assert_eq!(req.id, "1");
        assert_eq!(req.method, "status");
        assert!(req.params.is_null());
    }

    #[test]
    fn ok_line_shape() {
        let v = parse(&ok_line("7", json!({"node_id": "d75a"})));
        assert_eq!(v["id"], "7");
        assert_eq!(v["ok"], true);
        assert_eq!(v["result"]["node_id"], "d75a");
    }

    #[test]
    fn err_line_carries_machine_code() {
        let err = ControlError::new(Code::PeerNotAllowed, "unknown device");
        let v = parse(&err_line("9", &err));
        assert_eq!(v["ok"], false);
        assert_eq!(v["error"]["code"], "peer_not_allowed");
        assert_eq!(v["error"]["message"], "unknown device");
    }

    #[test]
    fn event_line_has_no_id() {
        let v = parse(&event_line("peer.connected", json!({"direct": true})));
        assert_eq!(v["event"], "peer.connected");
        assert_eq!(v["data"]["direct"], true);
        assert!(v.get("id").is_none());
    }

    #[test]
    fn hello_result_serializes_fields() {
        let v = serde_json::to_value(HelloResult {
            protocol_version: PROTOCOL_VERSION,
            role: "listen".into(),
            node_id: "d75a".into(),
            sidecar_version: "0.1.0".into(),
            tcp_port: 0,
        })
        .unwrap();
        assert_eq!(v["protocol_version"], 1);
        assert_eq!(v["role"], "listen");
    }
}
