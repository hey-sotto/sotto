// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The app-level control message plane carried peer to peer over iroh.
//!
//! Distinct from the local control socket (NDJSON, [`crate::control`]) and the
//! opaque HTTP data tunnel ([`crate::node`]): this is the tool-dispatch message
//! channel between the orchestrator and the phone, relayed by the sidecar over a
//! dedicated iroh stream on the [`crate::CTRL_ALPN`] protocol.
//!
//! Framing is **length-prefixed JSON** (tools.md section 3.1), not NDJSON,
//! because tool arguments and results can contain newlines:
//!
//! ```text
//! [4-byte big-endian uint32 length N][N bytes of UTF-8 JSON]
//! ```
//!
//! One frame is exactly one message object. The sidecar relays frames opaquely,
//! so an unknown future message `type` still crosses the link; the typed
//! [`ControlMessage`] model below pins the section-3 wire contract for the
//! endpoints (the Python orchestrator and the Kotlin app) and the conformance
//! tests, and lets either side (de)serialize a frame it does care about.

use std::io;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

/// The maximum control-frame length, 1 MiB (tools.md section 3.1). A larger
/// payload is a protocol error, not something to buffer, so the sidecar cannot be
/// driven to OOM by a peer that claims a huge frame.
pub const MAX_CTRL_FRAME: usize = 1 << 20;

/// Write one length-prefixed control frame to `w`.
///
/// The 4-byte big-endian length precedes the payload bytes verbatim. A payload
/// past [`MAX_CTRL_FRAME`] is rejected before anything is written, so a caller
/// cannot emit a frame the peer is bound to reject mid-stream.
///
/// Arguments:
///     w: The stream to write the frame to (an iroh `SendStream` in production).
///     payload: The UTF-8 JSON message body, at most [`MAX_CTRL_FRAME`] bytes.
pub async fn write_frame<W>(w: &mut W, payload: &[u8]) -> io::Result<()>
where
    W: AsyncWrite + Unpin,
{
    if payload.len() > MAX_CTRL_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "control frame exceeds the 1 MiB maximum",
        ));
    }
    let len = (payload.len() as u32).to_be_bytes();
    w.write_all(&len).await?;
    w.write_all(payload).await?;
    w.flush().await?;
    Ok(())
}

/// Read one length-prefixed control frame from `r`.
///
/// Returns `Ok(None)` on a clean end of stream (the peer closed between frames),
/// and an error if a length prefix announces a frame past [`MAX_CTRL_FRAME`] so an
/// oversized claim is refused rather than allocated.
///
/// Arguments:
///     r: The stream to read the frame from (an iroh `RecvStream` in production).
pub async fn read_frame<R>(r: &mut R) -> io::Result<Option<Vec<u8>>>
where
    R: AsyncRead + Unpin,
{
    let mut len_buf = [0u8; 4];
    match r.read_exact(&mut len_buf).await {
        Ok(_) => {}
        // A clean close between frames (or a truncated prefix as the peer went
        // away) ends the stream rather than surfacing as a hard error.
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => return Ok(None),
        Err(e) => return Err(e),
    }
    let len = u32::from_be_bytes(len_buf) as usize;
    if len == 0 {
        // Every frame is exactly one message object, so a zero-length frame is
        // malformed rather than an empty message; refuse it rather than yield bytes
        // that could only fail to decode downstream.
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "empty control frame",
        ));
    }
    if len > MAX_CTRL_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "control frame exceeds the 1 MiB maximum",
        ));
    }
    let mut buf = vec![0u8; len];
    r.read_exact(&mut buf).await?;
    Ok(Some(buf))
}

/// The current control-message protocol version (tools.md section 3.2).
pub const CTRL_PROTOCOL_VERSION: u32 = 1;

fn default_version() -> u32 {
    CTRL_PROTOCOL_VERSION
}

/// The canonical risk tier of a tool (tools.md section 5).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Risk {
    /// Read-only or trivially reversible; never confirmed by default.
    Low,
    /// Reads private data or a reversible change; may be set to ask per scope.
    Medium,
    /// Sends, spends, or changes device state; confirmed by default.
    High,
}

/// A human's decision on a confirmation card (tools.md section 3.5).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Decision {
    /// The human approved the call.
    Approved,
    /// The human declined the call.
    Denied,
}

/// The terminal status of a tool invocation (tools.md section 3.6).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ResultStatus {
    /// Executed successfully.
    Ok,
    /// The human declined a confirmation.
    Denied,
    /// Execution failed; the error object explains.
    Error,
    /// The OS permission or grant is missing, or the tool is not enabled.
    Unavailable,
    /// The phone gave up waiting.
    Timeout,
}

/// Why a turn was abandoned (tools.md section 3.7).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CancelReason {
    /// The user spoke over the assistant.
    BargeIn,
    /// The user explicitly cancelled.
    UserCancel,
    /// A timeout elapsed.
    Timeout,
    /// An error forced the abort.
    Error,
}

/// The error object on a non-ok [`ControlMessage::ToolResult`] (tools.md 3.6).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ToolError {
    /// A stable machine code.
    pub code: String,
    /// A human-readable explanation.
    pub message: String,
}

/// A single app-control message, internally tagged by its `type` (tools.md
/// section 3.2). Every variant carries the shared envelope fields inline so the
/// serialized form matches the spec byte for byte.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum ControlMessage {
    /// Dispatch a phone-side tool call (Mac to phone, section 3.3).
    #[serde(rename = "tool.invoke")]
    ToolInvoke {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// The agent turn this message belongs to.
        turn_id: String,
        /// Unix seconds, float.
        ts: f64,
        /// Equals the model `tool_calls[].id`; correlates the eventual result.
        invocation_id: String,
        /// The tool `name`.
        tool: String,
        /// The parsed, schema-validated arguments.
        arguments: Value,
        /// The resolved risk tier.
        risk: Risk,
        /// Whether the phone must obtain human approval before executing.
        requires_confirmation: bool,
        /// One-line plain-text summary for the confirmation card.
        summary: String,
    },
    /// The phone is showing a confirmation card and waiting on the human
    /// (phone to Mac, section 3.4).
    #[serde(rename = "tool.confirm_request")]
    ToolConfirmRequest {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// The agent turn this message belongs to.
        turn_id: String,
        /// Unix seconds, float.
        ts: f64,
        /// The invocation awaiting approval.
        invocation_id: String,
        /// The prompt shown to the human.
        prompt: String,
    },
    /// The human approved or denied (phone to Mac, section 3.5).
    #[serde(rename = "tool.confirm_decision")]
    ToolConfirmDecision {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// The agent turn this message belongs to.
        turn_id: String,
        /// Unix seconds, float.
        ts: f64,
        /// The invocation the decision applies to.
        invocation_id: String,
        /// Approved or denied.
        decision: Decision,
    },
    /// The terminal result for one `invocation_id` (phone to Mac, section 3.6).
    #[serde(rename = "tool.result")]
    ToolResult {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// The agent turn this message belongs to.
        turn_id: String,
        /// Unix seconds, float.
        ts: f64,
        /// The invocation this result terminates.
        invocation_id: String,
        /// The terminal status.
        status: ResultStatus,
        /// Tool output on `ok`, else null.
        output: Option<Value>,
        /// The error object on a non-ok status, else null.
        error: Option<ToolError>,
    },
    /// Abandon a turn (either direction, section 3.7).
    #[serde(rename = "turn.cancel")]
    TurnCancel {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// The agent turn to abandon.
        turn_id: String,
        /// Unix seconds, float.
        ts: f64,
        /// Why the turn was abandoned.
        reason: CancelReason,
    },
    /// The phone's granted-capability snapshot (phone to Mac, section 4.3). It
    /// rides the same control stream and is the phone's natural first frame on
    /// connect, so it opens the stream for the relay.
    #[serde(rename = "caps.report")]
    CapsReport {
        /// Protocol version, currently 1.
        #[serde(default = "default_version")]
        v: u32,
        /// Unique message id.
        id: String,
        /// Unix seconds, float.
        ts: f64,
        /// The capability keys the phone currently holds at the OS level.
        granted: Vec<String>,
        /// Whether the Shizuku bridge is authorized.
        shizuku: bool,
    },
}

/// Serialize a control message to its length-prefix-ready JSON body.
pub fn encode(msg: &ControlMessage) -> Vec<u8> {
    // A closed, derive-serialized set of plain data cannot fail to serialize.
    serde_json::to_vec(msg).expect("control message serializes")
}

/// Deserialize a control-frame body into a typed [`ControlMessage`].
///
/// Returns an error for an unknown `type` or a malformed body; a relay that only
/// forwards frames never calls this, so forward compatibility is preserved.
pub fn decode(bytes: &[u8]) -> serde_json::Result<ControlMessage> {
    serde_json::from_slice(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn round_trip(msg: &ControlMessage) -> ControlMessage {
        decode(&encode(msg)).expect("re-decodes")
    }

    #[test]
    fn tool_invoke_matches_the_spec_shape() {
        // The exact frame from tools.md section 3.3.
        let raw = r#"{
            "type": "tool.invoke",
            "v": 1,
            "id": "msg_01HZA",
            "turn_id": "turn_01HZ",
            "ts": 1751130000.123,
            "invocation_id": "call_abc123",
            "tool": "send_sms",
            "arguments": { "to": "+14155550123", "body": "running 10 late" },
            "risk": "high",
            "requires_confirmation": true,
            "summary": "Send SMS to +1 415 555 0123: \"running 10 late\""
        }"#;
        let msg = decode(raw.as_bytes()).expect("spec frame decodes");
        match &msg {
            ControlMessage::ToolInvoke {
                invocation_id,
                tool,
                risk,
                requires_confirmation,
                arguments,
                ..
            } => {
                assert_eq!(invocation_id, "call_abc123");
                assert_eq!(tool, "send_sms");
                assert_eq!(*risk, Risk::High);
                assert!(*requires_confirmation);
                assert_eq!(arguments["to"], "+14155550123");
            }
            other => panic!("expected tool.invoke, got {other:?}"),
        }
        // The re-encoded frame carries the discriminating tag and tier verbatim.
        let value: Value = serde_json::from_slice(&encode(&msg)).unwrap();
        assert_eq!(value["type"], "tool.invoke");
        assert_eq!(value["risk"], "high");
    }

    #[test]
    fn every_message_type_round_trips() {
        let messages = [
            ControlMessage::ToolInvoke {
                v: 1,
                id: "m1".into(),
                turn_id: "t1".into(),
                ts: 1.0,
                invocation_id: "call_1".into(),
                tool: "set_timer".into(),
                arguments: json!({"duration_seconds": 60}),
                risk: Risk::Low,
                requires_confirmation: false,
                summary: "Set a 60s timer".into(),
            },
            ControlMessage::ToolConfirmRequest {
                v: 1,
                id: "m2".into(),
                turn_id: "t1".into(),
                ts: 2.0,
                invocation_id: "call_1".into(),
                prompt: "Send this text?".into(),
            },
            ControlMessage::ToolConfirmDecision {
                v: 1,
                id: "m3".into(),
                turn_id: "t1".into(),
                ts: 3.0,
                invocation_id: "call_1".into(),
                decision: Decision::Approved,
            },
            ControlMessage::ToolResult {
                v: 1,
                id: "m4".into(),
                turn_id: "t1".into(),
                ts: 4.0,
                invocation_id: "call_1".into(),
                status: ResultStatus::Ok,
                output: Some(json!({"delivered": true})),
                error: None,
            },
            ControlMessage::ToolResult {
                v: 1,
                id: "m5".into(),
                turn_id: "t1".into(),
                ts: 5.0,
                invocation_id: "call_2".into(),
                status: ResultStatus::Denied,
                output: None,
                error: Some(ToolError {
                    code: "user_denied".into(),
                    message: "User declined.".into(),
                }),
            },
            ControlMessage::TurnCancel {
                v: 1,
                id: "m6".into(),
                turn_id: "t1".into(),
                ts: 6.0,
                reason: CancelReason::BargeIn,
            },
            ControlMessage::CapsReport {
                v: 1,
                id: "m7".into(),
                ts: 7.0,
                granted: vec!["sms".into(), "alarms".into()],
                shizuku: true,
            },
        ];
        for msg in &messages {
            assert_eq!(&round_trip(msg), msg, "round trip changed {msg:?}");
        }
    }

    #[test]
    fn cancel_reason_and_status_use_spec_wire_strings() {
        let cancel = ControlMessage::TurnCancel {
            v: 1,
            id: "m".into(),
            turn_id: "t".into(),
            ts: 1.0,
            reason: CancelReason::BargeIn,
        };
        let value: Value = serde_json::from_slice(&encode(&cancel)).unwrap();
        assert_eq!(value["reason"], "barge_in");

        let result = ControlMessage::ToolResult {
            v: 1,
            id: "m".into(),
            turn_id: "t".into(),
            ts: 1.0,
            invocation_id: "c".into(),
            status: ResultStatus::Unavailable,
            output: None,
            error: None,
        };
        let value: Value = serde_json::from_slice(&encode(&result)).unwrap();
        assert_eq!(value["status"], "unavailable");
        // A non-ok result keeps `output`/`error` present as null (section 3.6).
        assert!(value["output"].is_null());
        assert!(value["error"].is_null());
    }

    #[test]
    fn version_defaults_to_one_when_absent() {
        let raw = r#"{"type":"turn.cancel","id":"m","turn_id":"t","ts":1.0,"reason":"timeout"}"#;
        match decode(raw.as_bytes()).unwrap() {
            ControlMessage::TurnCancel { v, .. } => assert_eq!(v, CTRL_PROTOCOL_VERSION),
            other => panic!("expected turn.cancel, got {other:?}"),
        }
    }

    #[tokio::test]
    async fn frame_round_trips_over_a_duplex() {
        let (mut a, mut b) = tokio::io::duplex(4096);
        let payload = b"{\"type\":\"tool.result\"}\nwith an embedded newline";
        write_frame(&mut a, payload).await.unwrap();
        drop(a);
        let got = read_frame(&mut b).await.unwrap().expect("a frame");
        assert_eq!(got, payload);
        // The next read after the writer closed is a clean end of stream.
        assert!(read_frame(&mut b).await.unwrap().is_none());
    }

    #[tokio::test]
    async fn writing_past_the_ceiling_is_refused() {
        let (mut a, _b) = tokio::io::duplex(64);
        let payload = vec![0u8; MAX_CTRL_FRAME + 1];
        let err = write_frame(&mut a, &payload).await.unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);
    }

    #[tokio::test]
    async fn a_length_prefix_past_the_ceiling_is_rejected() {
        // A peer that claims a frame larger than 1 MiB must be refused before the
        // buffer is allocated, not trusted.
        let (mut a, mut b) = tokio::io::duplex(64);
        let claim = (MAX_CTRL_FRAME as u32 + 1).to_be_bytes();
        a.write_all(&claim).await.unwrap();
        a.flush().await.unwrap();
        let err = read_frame(&mut b).await.unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    }

    #[tokio::test]
    async fn a_zero_length_frame_is_rejected() {
        // A length prefix of 0 is a malformed frame, not an empty message.
        let (mut a, mut b) = tokio::io::duplex(64);
        a.write_all(&0u32.to_be_bytes()).await.unwrap();
        a.flush().await.unwrap();
        let err = read_frame(&mut b).await.unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    }
}
