// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import TransportClient
import XCTest

final class TransportClientTests: XCTestCase {
    func testProtocolConstantsMatchTheTransportSpec() {
        XCTAssertEqual(SidecarConstants.protocolVersion, 1)
        XCTAssertEqual(SidecarConstants.dataALPN, "sotto/data/1")
        XCTAssertEqual(SidecarConstants.pairingALPN, "sotto/pair/1")
    }

    func testDefaultSocketPathIsUnderApplicationSupport() {
        let path = SidecarConstants.defaultSocketPath
        XCTAssertTrue(
            path.hasSuffix("Library/Application Support/SOTTO/sidecar.sock"),
            "unexpected default socket path: \(path)"
        )
    }

    func testClientDefaultsToTheStandardSocketPath() {
        let client = SidecarClient()
        XCTAssertEqual(client.socketPath, SidecarConstants.defaultSocketPath)
    }
}

/// Exercises the control-channel session against a scripted fake so the request
/// encoding, response correlation, and event handling are covered without a live
/// sidecar. The scripted lines mirror the worked transcript in transport.md section 8.1.
final class SidecarSessionTests: XCTestCase {
    func testHelloNegotiatesAndReturnsIdentity() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"protocol_version":1,"role":"listen","node_id":"d75ae0"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let hello = try await session.hello(client: "mac-app", clientVersion: "0.1.0")

        XCTAssertEqual(hello.protocolVersion, 1)
        XCTAssertEqual(hello.role, "listen")
        XCTAssertEqual(hello.nodeId, "d75ae0")

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"hello""#), "unexpected request: \(sent)")
        XCTAssertTrue(sent.contains(#""protocol_min":1"#), "unexpected request: \(sent)")
    }

    func testPairingOfferReturnsTicketAndNonce() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"ticket":"nodeac4h2z2","window_s":120,"nonce":"b3f19a"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let offer = try await session.offer(label: "Pixel 8 (work)")

        XCTAssertEqual(offer.ticket, "nodeac4h2z2")
        XCTAssertEqual(offer.windowS, 120)
        XCTAssertEqual(offer.nonce, "b3f19a")

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"pair.offer""#), "unexpected request: \(sent)")
        XCTAssertTrue(sent.contains(#""label":"Pixel 8 (work)""#), "unexpected request: \(sent)")
    }

    func testAwaitSasReadsThePairingEvent() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"event":"pairing.sas","data":{"digits":"418 209","peer_node_id":"a91c7f"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let sas = try await session.awaitSas()

        XCTAssertEqual(sas.digits, "418 209")
        XCTAssertEqual(sas.peerNodeId, "a91c7f")
    }

    func testConfirmSendsMatchNotMatchedAndReturnsTrustedPeer() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"trusted_node_id":"a91c7f"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let peer = try await session.confirm(match: true)

        XCTAssertEqual(peer.trustedNodeId, "a91c7f")

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"pair.confirm""#), "unexpected request: \(sent)")
        XCTAssertTrue(sent.contains(#""match":true"#), "the confirm field is `match`, not `matched`: \(sent)")
        XCTAssertFalse(sent.contains("matched"), "the confirm field is `match`, not `matched`: \(sent)")
    }

    func testFullPairingDanceInOrder() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"protocol_version":1,"role":"listen","node_id":"d75ae0"}}"#,
            #"{"id":"2","ok":true,"result":{"ticket":"nodeac4h2z2","window_s":120,"nonce":"b3f19a"}}"#,
            #"{"event":"pairing.sas","data":{"digits":"418 209","peer_node_id":"a91c7f"}}"#,
            #"{"id":"3","ok":true,"result":{"trusted_node_id":"a91c7f"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        _ = try await session.hello(client: "mac-app", clientVersion: "0.1.0")
        let offer = try await session.offer(label: nil)
        let sas = try await session.awaitSas()
        let peer = try await session.confirm(match: true)

        XCTAssertEqual(offer.ticket, "nodeac4h2z2")
        XCTAssertEqual(sas.digits, "418 209")
        XCTAssertEqual(peer.trustedNodeId, "a91c7f")
    }

    func testAnEventArrivingBeforeAResponseIsBufferedNotDropped() async throws {
        // The SAS event races ahead of the offer response on the wire; the offer call
        // must buffer it so a later awaitSas() still sees it.
        let channel = FakeControlChannel(lines: [
            #"{"event":"pairing.sas","data":{"digits":"111 222","peer_node_id":"a91c7f"}}"#,
            #"{"id":"1","ok":true,"result":{"ticket":"t","window_s":120,"nonce":"n"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let offer = try await session.offer(label: nil)
        let sas = try await session.awaitSas()

        XCTAssertEqual(offer.ticket, "t")
        XCTAssertEqual(sas.digits, "111 222")
    }

    func testRpcErrorSurfacesTheMachineCode() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":false,"error":{"code":"already_pairing","message":"already pairing"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        do {
            _ = try await session.offer(label: nil)
            XCTFail("expected the offer to throw")
        } catch let SidecarError.rpc(code, _) {
            XCTAssertEqual(code, "already_pairing")
        }
    }

    func testStatusReportsEndpointHealth() async throws {
        // transport.md section 2.6: `status` returns bound, relay-connected, the number
        // of trusted peers, and the number of active tunnels. `bound` is the field the
        // mac-app's readiness probe reads: a sidecar whose endpoint never bound is up
        // but cannot carry a byte.
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":"# +
                #"{"bound":true,"relay_connected":false,"trusted_peers":2,"active_tunnels":1}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let status = try await session.status()

        XCTAssertTrue(status.bound)
        XCTAssertFalse(status.relayConnected)
        XCTAssertEqual(status.trustedPeers, 2)
        XCTAssertEqual(status.activeTunnels, 1)

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"status""#), "unexpected request: \(sent)")
    }

    func testAClosedChannelThrows() async throws {
        let channel = FakeControlChannel(lines: [])
        let session = SidecarSession(channel: channel)

        do {
            _ = try await session.offer(label: nil)
            XCTFail("expected a closed-channel error")
        } catch {
            XCTAssertEqual(error as? SidecarError, .closed)
        }
    }
}

/// A scripted control channel: it hands out `lines` in order on each `recvLine()` and
/// records every line the session sends, so tests can assert on the request wire.
actor FakeControlChannel: ControlChannel {
    private var lines: [String]
    private var sent: [String] = []

    init(lines: [String]) {
        self.lines = lines
    }

    func send(_ line: String) async throws {
        sent.append(line)
    }

    func recvLine() async throws -> String? {
        lines.isEmpty ? nil : lines.removeFirst()
    }

    func sentLines() -> [String] {
        sent
    }
}
