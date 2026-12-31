// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import SottoDesign
@testable import SottoWorkspace
import Testing
import TransportClient

@Suite("Device presentation")
struct DevicePresentationTests {
    /// A fixed clock, so "how long ago" is a pure function in these tests.
    private let now = Date(timeIntervalSince1970: 1_782_940_000)

    @Test("a device that has connected reads as how long ago it was")
    func lastSeenIsRelative() {
        #expect(DeviceListRow.lastSeenLabel(1_782_939_970, now: now) == "Seen just now")
        #expect(DeviceListRow.lastSeenLabel(1_782_939_000, now: now) == "Seen 16 minutes ago")
        #expect(DeviceListRow.lastSeenLabel(1_782_853_600, now: now) == "Seen 1 day ago")
    }

    @Test("a device paired but never used says so plainly")
    func neverSeenIsNamed() {
        // Not "Seen never" and not a fabricated timestamp: paired-and-unused is a real
        // state (the phone was never pointed at this Mac) and worth reading as one.
        #expect(DeviceListRow.lastSeenLabel(nil, now: now) == "Never connected")
    }

    @Test("a clock that ran backwards still reads as recent, not as the future")
    func aFutureTimestampIsClamped() {
        // The stamp comes from the Mac's own clock, but an NTP step or a restored
        // backup can leave one slightly ahead; "in 2 minutes" would read as a bug.
        #expect(DeviceListRow.lastSeenLabel(1_782_940_120, now: now) == "Seen just now")
    }

    @Test("a device out of use has a visible dot that is not the live teal")
    func seenTints() {
        let now = Date(timeIntervalSince1970: 2_000_000_000)
        #expect(DeviceListRow.seenTint(2_000_000_000 - 60, now: now) == SottoColor.teal)
        #expect(DeviceListRow.seenTint(2_000_000_000 - 30 * 24 * 60 * 60, now: now) == SottoColor.slate)
        #expect(DeviceListRow.seenTint(nil, now: now) == SottoColor.slate)
    }

    @Test("a role is named for what the device does, not for its transport role")
    func roleReadsAsAJob() {
        // "dialer" is transport vocabulary; the Devices pane is read by someone who
        // owns a phone, not by someone debugging iroh.
        #expect(DeviceListRow.roleLabel("dialer") == "Phone")
        #expect(DeviceListRow.roleLabel("listener") == "Mac")
        #expect(DeviceListRow.roleLabel("something-new") == "something-new")
    }

    @Test("a pairing date is a plain absolute date")
    func pairedAtIsAbsolute() {
        let text = DeviceDetailView.pairedLabel(makeTrustedDevice("aaa", addedAt: 1_782_931_200))
        #expect(!text.isEmpty)
        #expect(!text.contains("1782931200"), "a raw unix stamp is not a date a human reads")
    }
}
