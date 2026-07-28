// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import Testing
import TransportClient

/// The Devices surface: reading the trust store, relabelling a paired phone, and
/// unpairing one (`docs/specs/transport.md` sections 5.3 and 5.5).
@MainActor
@Suite("Devices model")
struct DevicesModelTests {
    // MARK: - Loading

    @Test("load lists the trusted peers, most recently seen first")
    func loadListsTheTrustStore() async {
        let service = FakeDevicesService()
        service.devices = [
            makeTrustedDevice("aaa", label: "Old tablet", lastSeen: 1000),
            makeTrustedDevice("bbb", label: "Pixel 8", lastSeen: 9000),
            makeTrustedDevice("ccc", label: "Never used", lastSeen: nil),
        ]
        let model = DevicesModel(service: service)

        await model.load()

        // The device in daily use is the one the human came here to look at; the one
        // paired and never used sorts last rather than jumping the queue.
        #expect(model.devices.map(\.nodeId) == ["bbb", "aaa", "ccc"])
        #expect(model.phase == .idle)
        #expect(model.errorMessage == nil)
    }

    @Test("load opens the first device and keeps an open one across reloads")
    func loadKeepsTheOpenDevice() async {
        let service = FakeDevicesService()
        service.devices = [
            makeTrustedDevice("aaa", label: "Pixel 8", lastSeen: 9000),
            makeTrustedDevice("bbb", label: "Tablet", lastSeen: 1000),
        ]
        let model = DevicesModel(service: service)

        await model.load()
        #expect(model.selection == "aaa")

        model.select("bbb")
        await model.load()
        #expect(model.selection == "bbb")
    }

    @Test("an open device the trust store no longer has falls back to the first row")
    func loadReconcilesAStaleSelection() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa"), makeTrustedDevice("bbb")]
        let model = DevicesModel(service: service)
        await model.load()
        model.select("bbb")

        service.devices = [makeTrustedDevice("aaa")]
        await model.load()

        #expect(model.selection == "aaa")
    }

    @Test("an empty trust store leaves nothing open")
    func loadWithNoPairedDevices() async {
        let model = DevicesModel(service: FakeDevicesService())

        await model.load()

        #expect(model.devices.isEmpty)
        #expect(model.selection == nil)
    }

    @Test("a failed read is reported and leaves the surface idle")
    func loadFailureIsReported() async {
        let service = FakeDevicesService()
        service.listFailure = FakeDevicesFailure.boom
        let model = DevicesModel(service: service)

        await model.load()

        #expect(model.errorMessage != nil)
        #expect(model.phase == .idle)
    }

    @Test("a read that works clears the banner the failed one left up")
    func aSuccessfulReadClearsTheError() async {
        let service = FakeDevicesService()
        service.listFailure = FakeDevicesFailure.boom
        let model = DevicesModel(service: service)
        await model.load()
        #expect(model.errorMessage != nil)

        // The sidecar was started from the Services pane and Refresh was clicked.
        service.listFailure = nil
        service.devices = [makeTrustedDevice("aaa")]
        await model.load()

        #expect(model.errorMessage == nil)
        #expect(model.devices.map(\.nodeId) == ["aaa"])
    }

    // MARK: - Renaming

    @Test("renaming writes the label and re-reads the listing")
    func renameWritesAndRereads() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "Pixel 8")]
        let model = DevicesModel(service: service)
        await model.load()

        await model.rename(nodeId: "aaa", to: "Work phone")

        #expect(service.renames.map(\.label) == ["Work phone"])
        #expect(model.devices.first?.label == "Work phone")
        #expect(model.phase == .idle)
    }

    @Test("renaming trims the label before sending it")
    func renameTrims() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "Pixel 8")]
        let model = DevicesModel(service: service)
        await model.load()

        await model.rename(nodeId: "aaa", to: "  Work phone \n")

        #expect(service.renames.map(\.label) == ["Work phone"])
    }

    @Test("a blank name is refused without reaching the sidecar")
    func renameRefusesABlankLabel() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "Pixel 8")]
        let model = DevicesModel(service: service)
        await model.load()

        await model.rename(nodeId: "aaa", to: "   ")

        #expect(service.renames.isEmpty)
        #expect(model.errorMessage != nil)
        #expect(model.devices.first?.label == "Pixel 8")
    }

    @Test("a rename that is already the current label does nothing")
    func renameToTheSameLabelIsANoOp() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "Pixel 8")]
        let model = DevicesModel(service: service)
        await model.load()

        await model.rename(nodeId: "aaa", to: "Pixel 8")

        #expect(service.renames.isEmpty)
        #expect(model.errorMessage == nil)
    }

    @Test("a failed rename leaves the old label in place")
    func renameFailureKeepsTheOldLabel() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "Pixel 8")]
        let model = DevicesModel(service: service)
        await model.load()
        service.renameFailure = FakeDevicesFailure.boom

        await model.rename(nodeId: "aaa", to: "Work phone")

        #expect(model.errorMessage != nil)
        // Nothing is written optimistically: a label the sidecar rejected must not
        // sit in the list looking saved.
        #expect(model.devices.first?.label == "Pixel 8")
        #expect(model.phase == .idle)
    }

    // MARK: - Revoking

    @Test("revoking drops the device and closes it")
    func revokeDropsTheDevice() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa"), makeTrustedDevice("bbb")]
        let model = DevicesModel(service: service)
        await model.load()
        model.select("bbb")

        await model.revoke(nodeId: "bbb")

        #expect(service.revoked == ["bbb"])
        #expect(model.devices.map(\.nodeId) == ["aaa"])
        #expect(model.selection == "aaa")
        #expect(model.errorMessage == nil)
    }

    @Test("revoking says so when it cut a live connection off")
    func revokeReportsTeardown() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa")]
        service.tornDown = 1
        let model = DevicesModel(service: service)
        await model.load()

        await model.revoke(nodeId: "aaa")

        // Revocation is immediate, not lazy (transport spec 5.3), so a phone that was
        // mid-turn is named as cut off rather than silently dropped.
        #expect(model.notice != nil)
    }

    @Test("revoking with nothing connected says nothing extra")
    func revokeWithNoLiveConnection() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa")]
        let model = DevicesModel(service: service)
        await model.load()

        await model.revoke(nodeId: "aaa")

        #expect(model.notice == nil)
    }

    @Test("a failed revoke keeps the device listed")
    func revokeFailureKeepsTheDevice() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa")]
        let model = DevicesModel(service: service)
        await model.load()
        service.revokeFailure = FakeDevicesFailure.boom

        await model.revoke(nodeId: "aaa")

        #expect(model.errorMessage != nil)
        // A peer the sidecar still trusts must keep its row, or the pane would claim
        // an unpairing that did not happen.
        #expect(model.devices.map(\.nodeId) == ["aaa"])
        #expect(model.phase == .idle)
    }

    // MARK: - Races

    @Test("a slow read that lands late does not overwrite a newer one")
    func aLateReadIsDropped() async {
        let service = FakeDevicesService()
        service.devices = [makeTrustedDevice("aaa", label: "stale")]
        service.parksList = true
        let model = DevicesModel(service: service)
        let slow = Task { await model.load() }
        await settle { service.listCalls == 1 }

        service.parksList = false
        service.devices = [makeTrustedDevice("bbb", label: "fresh")]
        await model.load()
        service.releaseList()
        await slow.value

        // The pane's own `task` and the toolbar's Refresh can overlap, and the older
        // answer arriving last would repaint the list with devices that moved on.
        #expect(model.devices.map(\.nodeId) == ["bbb"])
    }
}
