// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The `hello` result (transport.md section 2.5): the negotiated protocol version and
/// the sidecar's own identity. Field names mirror the wire JSON.
public struct SidecarHello: Sendable, Equatable {
    /// The single protocol version both sides will use.
    public let protocolVersion: Int
    /// This sidecar's role, `listen` on the Mac.
    public let role: String
    /// This sidecar's own NodeId (hex-encoded ed25519 public key).
    public let nodeId: String
    /// The sidecar build version, informational and absent on older sidecars.
    public let sidecarVersion: String?

    private enum CodingKeys: String, CodingKey {
        case protocolVersion = "protocol_version"
        case role
        case nodeId = "node_id"
        case sidecarVersion = "sidecar_version"
    }
}

/// The `pair.offer` result (transport.md sections 4.4 and 8.1): the ticket to render as
/// a QR code, the single-use window, and the anti-replay nonce.
public struct PairOffer: Sendable, Equatable {
    /// The iroh node ticket (base32) the dialer scans.
    public let ticket: String
    /// The pairing window in seconds before the offer expires.
    public let windowS: Int
    /// The random nonce that binds this single-use offer.
    public let nonce: String

    /// Creates an offer value. Useful for building fakes and previews.
    public init(ticket: String, windowS: Int, nonce: String) {
        self.ticket = ticket
        self.windowS = windowS
        self.nonce = nonce
    }

    private enum CodingKeys: String, CodingKey {
        case ticket
        case windowS = "window_s"
        case nonce
    }
}

/// The `pairing.sas` event data (transport.md section 8.1): the six digits to display
/// and the peer whose screen shows the same digits.
public struct PairingSas: Sendable, Equatable {
    /// The 6-digit short-auth-string, grouped `NNN NNN`.
    public let digits: String
    /// The peer NodeId this SAS authenticates.
    public let peerNodeId: String

    /// Creates a SAS value. Useful for building fakes and previews.
    public init(digits: String, peerNodeId: String) {
        self.digits = digits
        self.peerNodeId = peerNodeId
    }

    private enum CodingKeys: String, CodingKey {
        case digits
        case peerNodeId = "peer_node_id"
    }
}

/// The `status` result (transport.md section 2.6): the sidecar endpoint's own health.
///
/// `bound` is the load-bearing field for a supervisor: a sidecar process can be alive
/// with no bound iroh endpoint, in which case it carries nothing and liveness alone
/// would call it healthy.
public struct SidecarStatus: Sendable, Equatable {
    /// Whether the iroh endpoint is bound to at least one local socket.
    public let bound: Bool
    /// Whether the endpoint currently holds a connection to a home relay.
    public let relayConnected: Bool
    /// How many trusted (non-revoked) peers are in the allowlist.
    public let trustedPeers: Int
    /// How many tunnels are currently open.
    public let activeTunnels: Int

    /// Creates a status value. Useful for building fakes and previews.
    public init(bound: Bool, relayConnected: Bool, trustedPeers: Int, activeTunnels: Int) {
        self.bound = bound
        self.relayConnected = relayConnected
        self.trustedPeers = trustedPeers
        self.activeTunnels = activeTunnels
    }

    private enum CodingKeys: String, CodingKey {
        case bound
        case relayConnected = "relay_connected"
        case trustedPeers = "trusted_peers"
        case activeTunnels = "active_tunnels"
    }
}

/// The `pair.confirm` result (transport.md section 8.1): the peer now in the trust store.
public struct TrustedPeer: Sendable, Equatable {
    /// The peer NodeId added to the allowlist.
    public let trustedNodeId: String

    /// Creates a trusted-peer value. Useful for building fakes and previews.
    public init(trustedNodeId: String) {
        self.trustedNodeId = trustedNodeId
    }

    private enum CodingKeys: String, CodingKey {
        case trustedNodeId = "trusted_node_id"
    }
}

extension SidecarHello: Decodable {}
extension SidecarStatus: Decodable {}
extension PairOffer: Decodable {}
extension PairingSas: Decodable {}
extension TrustedPeer: Decodable {}

/// The narrow control surface the pairing UI drives (transport.md section 4.2).
///
/// It is the listener-side pairing dance and nothing else, so the `PairingModel` can be
/// tested against a fake without a live sidecar. `SidecarSession` is the real conformer.
public protocol PairingDriver: Sendable {
    /// Opens a single-use pairing window and returns the ticket to display.
    func offer(label: String?) async throws -> PairOffer
    /// Waits for the SAS digits to show the human.
    func awaitSas() async throws -> PairingSas
    /// Commits or rejects trust after the human compares the digits.
    func confirm(match: Bool) async throws -> TrustedPeer
    /// Aborts an in-flight pairing.
    func cancel() async throws
}

extension SidecarSession: PairingDriver {}

/// A live control-channel session with the sidecar (transport.md section 2).
///
/// It owns the request `id` counter, correlates responses by `id`, and buffers any
/// server-to-client events (`pairing.sas`) that arrive while a request is in flight so a
/// later `awaitSas()` still sees them. The mac-app drives the listener pairing dance
/// through it: `hello`, then `offer`, then `awaitSas`, then `confirm`.
public actor SidecarSession {
    private let channel: ControlChannel
    private var nextRequestId = 1
    private var bufferedEvents: [ControlEvent] = []

    /// Creates a session over an open control channel.
    ///
    /// - Parameter channel: The connected control channel to speak NDJSON on.
    public init(channel: ControlChannel) {
        self.channel = channel
    }

    /// Greets the sidecar, negotiating the protocol version (transport.md 2.5).
    ///
    /// - Parameters:
    ///   - client: A short client identifier, `mac-app` here.
    ///   - clientVersion: The mac-app version string.
    /// - Returns: The sidecar's negotiated identity.
    public func hello(client: String, clientVersion: String) async throws -> SidecarHello {
        try await call(
            method: "hello",
            params: [
                "client": .string(client),
                "client_version": .string(clientVersion),
                "protocol_min": .int(SidecarConstants.protocolVersion),
                "protocol_max": .int(SidecarConstants.protocolVersion),
            ]
        )
    }

    /// Reads the endpoint's own health (transport.md section 2.6).
    ///
    /// - Returns: Whether the endpoint is bound and relay-connected, plus the trusted
    ///   peer and active tunnel counts.
    public func status() async throws -> SidecarStatus {
        try await call(method: "status", params: [:])
    }

    /// Opens a single-use pairing window and returns the ticket (transport.md 4.4).
    ///
    /// - Parameter label: An optional human label recorded for the peer.
    /// - Returns: The ticket, window, and nonce.
    public func offer(label: String?) async throws -> PairOffer {
        var params: [String: JSONValue] = [:]
        if let label {
            params["label"] = .string(label)
        }
        return try await call(method: "pair.offer", params: params)
    }

    /// Waits for the `pairing.sas` event carrying the digits to display (4.3, 8.1).
    ///
    /// - Returns: The SAS digits and the peer they authenticate.
    public func awaitSas() async throws -> PairingSas {
        if let index = bufferedEvents.firstIndex(where: { $0.name == "pairing.sas" }) {
            let event = bufferedEvents.remove(at: index)
            return try decode(PairingSas.self, from: event.data)
        }
        while true {
            switch try await readMessage() {
            case let .event(event) where event.name == "pairing.sas":
                return try decode(PairingSas.self, from: event.data)
            case let .event(event):
                bufferedEvents.append(event)
            case .response:
                // A stray response with no in-flight request; ignore and keep reading.
                continue
            }
        }
    }

    /// Commits trust after the human compares the SAS (transport.md 8.1).
    ///
    /// The confirm field is `match`, not `matched`.
    ///
    /// - Parameter match: True if the digits matched on both screens.
    /// - Returns: The peer added to the trust store.
    public func confirm(match: Bool) async throws -> TrustedPeer {
        try await call(method: "pair.confirm", params: ["match": .bool(match)])
    }

    /// Aborts an in-flight pairing (transport.md section 2.6).
    public func cancel() async throws {
        _ = try await call(method: "pair.cancel", params: [:]) as EmptyResult
    }

    /// Sends a request and returns the decoded `result`, correlating by `id` and
    /// buffering any events seen while waiting.
    ///
    /// Internal rather than private so the trust-administration calls can live in
    /// their own file (`TrustAdmin.swift`) instead of growing this one.
    func call<Result: Decodable>(
        method: String,
        params: [String: JSONValue]
    ) async throws -> Result {
        let id = String(nextRequestId)
        nextRequestId += 1
        let request: [String: JSONValue] = [
            "id": .string(id),
            "method": .string(method),
            "params": .object(params),
        ]
        let line = try encodeLine(.object(request))
        try await channel.send(line)

        while true {
            switch try await readMessage() {
            case let .event(event):
                bufferedEvents.append(event)
            case let .response(response):
                guard response.id == id else {
                    continue
                }
                if let error = response.error {
                    throw SidecarError.rpc(code: error.code, message: error.message)
                }
                return try decode(Result.self, from: response.result)
            }
        }
    }

    /// Reads and classifies one control line as a response or an event.
    private func readMessage() async throws -> ControlMessage {
        guard let line = try await channel.recvLine() else {
            throw SidecarError.closed
        }
        return try parseControlMessage(line)
    }
}

/// A control-channel message: either a correlated response or an unsolicited event.
enum ControlMessage {
    case response(ControlResponse)
    case event(ControlEvent)
}

/// A parsed response line (transport.md section 2.3).
struct ControlResponse {
    let id: String
    let result: JSONValue?
    let error: ControlError?
}

/// A structured sidecar error (transport.md section 2.4).
struct ControlError {
    let code: String
    let message: String
}

/// A parsed event line (transport.md section 2.3).
struct ControlEvent {
    let name: String
    let data: JSONValue?
}

/// A response type for calls whose `result` is ignored.
private struct EmptyResult: Decodable {}
