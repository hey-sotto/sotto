// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import TransportClient
import XCTest

/// The trust-administration half of the control session (transport.md sections 2.6
/// and 5.5): the three calls the Devices pane is built on, driven against scripted
/// lines so the decoding and the request wire are covered with no sidecar.
final class TrustAdminTests: XCTestCase {
    func testTrustListDecodesEveryFieldTheDevicesPaneShows() async throws {
        let channel = FakeControlChannel(lines: [
            #"""
            {"id":"1","ok":true,"result":{"peers":[{"node_id":"a91c7f","label":"Pixel 8",\#
            "role":"dialer","added_at":1782931200,"added_via":"pair-sas-v1","revoked":false,\#
            "revoked_at":null,"last_seen":1782934800}]}}
            """#,
        ])
        let session = SidecarSession(channel: channel)

        let devices = try await session.trustList()

        XCTAssertEqual(devices.count, 1)
        let device = try XCTUnwrap(devices.first)
        XCTAssertEqual(device.nodeId, "a91c7f")
        XCTAssertEqual(device.label, "Pixel 8")
        XCTAssertEqual(device.role, "dialer")
        XCTAssertEqual(device.addedAt, 1_782_931_200)
        XCTAssertEqual(device.addedVia, "pair-sas-v1")
        XCTAssertEqual(device.lastSeen, 1_782_934_800)
        XCTAssertEqual(device.id, "a91c7f", "the NodeId is the stable list identity")

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"trust.list""#), "unexpected request: \(sent)")
    }

    func testATrustedPeerThatHasNeverConnectedHasNoLastSeen() async throws {
        let channel = FakeControlChannel(lines: [
            #"""
            {"id":"1","ok":true,"result":{"peers":[{"node_id":"a91c7f","label":"Pixel 8",\#
            "role":"dialer","added_at":1782931200,"added_via":"pair-sas-v1","revoked":false}]}}
            """#,
        ])
        let session = SidecarSession(channel: channel)

        let devices = try await session.trustList()

        XCTAssertNil(devices.first?.lastSeen)
    }

    func testAnEmptyTrustStoreListsNoDevices() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"peers":[]}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let devices = try await session.trustList()

        XCTAssertTrue(devices.isEmpty)
    }

    func testRenameSendsTheNodeIdAndLabel() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"node_id":"a91c7f","label":"Work phone"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        try await session.trustRename(nodeId: "a91c7f", label: "Work phone")

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"trust.rename""#), "unexpected request: \(sent)")
        XCTAssertTrue(sent.contains(#""node_id":"a91c7f""#), "unexpected request: \(sent)")
        XCTAssertTrue(sent.contains(#""label":"Work phone""#), "unexpected request: \(sent)")
    }

    func testRevokeReportsHowManyLiveConnectionsItDropped() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":true,"result":{"revoked_node_id":"a91c7f","torn_down":1}}"#,
        ])
        let session = SidecarSession(channel: channel)

        let revoked = try await session.trustRevoke(nodeId: "a91c7f")

        XCTAssertEqual(revoked.revokedNodeId, "a91c7f")
        XCTAssertEqual(revoked.tornDown, 1)

        let sentLines = await channel.sentLines()
        let sent = try XCTUnwrap(sentLines.first)
        XCTAssertTrue(sent.contains(#""method":"trust.revoke""#), "unexpected request: \(sent)")
    }

    func testRevokingAPeerTheSidecarDoesNotKnowSurfacesTheMachineCode() async throws {
        let channel = FakeControlChannel(lines: [
            #"{"id":"1","ok":false,"error":{"code":"not_paired","message":"no such peer"}}"#,
        ])
        let session = SidecarSession(channel: channel)

        do {
            _ = try await session.trustRevoke(nodeId: "deadbeef")
            XCTFail("expected the revoke to throw")
        } catch let SidecarError.rpc(code, message) {
            XCTAssertEqual(code, "not_paired")
            XCTAssertEqual(message, "no such peer")
        }
    }
}
