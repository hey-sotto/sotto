// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Unit tests for [MacPeerStore], the record of the Mac this phone paired with.
 *
 * The load-bearing case is the unpaired one (issue #247): before pairing there is no
 * dial target at all. The store must report that honestly rather than fall back to a
 * hardcoded bring-up peer, since dial trust comes only from pairing
 * (docs/specs/transport.md sections 4 and 5).
 */
class MacPeerStoreTest {
    @get:Rule
    val temporaryFolder = TemporaryFolder()

    private fun storeAt(name: String = "mac-peer.json"): Pair<MacPeerStore, File> {
        val file = File(temporaryFolder.root, name)
        return MacPeerStore(file) to file
    }

    @Test
    fun reportsNoPeerBeforePairing() {
        val (store, _) = storeAt()

        assertNull(store.load())
    }

    @Test
    fun roundTripsTheSavedPeer() {
        val (store, _) = storeAt()
        val peer =
            MacPeer(
                nodeId = "d75a3f0e2764843cf230ae041398e141bab711e4cd79d139ae44fc584a6bf4e0",
                relayUrl = "https://relay.example/",
                directAddresses = listOf("10.0.0.5:60900"),
            )

        store.save(peer)

        assertEquals(peer, store.load())
    }

    @Test
    fun rePairingReplacesTheEarlierPeer() {
        val (store, _) = storeAt()
        store.save(MacPeer(nodeId = "a".repeat(NODE_ID_HEX_CHARS)))

        val rePaired = MacPeer(nodeId = "b".repeat(NODE_ID_HEX_CHARS), relayUrl = "https://relay.example/")
        store.save(rePaired)

        assertEquals(rePaired, store.load())
    }

    @Test
    fun theSettingsRelayOverrideReplacesTheOneTheTicketAdvertised() {
        // The relay a user pins in settings (issue #299) has to reach every dial path, and they
        // all read the peer through this store (docs/specs/config-and-secrets.md section 9).
        val file = File(temporaryFolder.root, "mac-peer.json")
        val peer =
            MacPeer(
                nodeId = "a".repeat(NODE_ID_HEX_CHARS),
                relayUrl = "https://ticket-relay.example/",
                directAddresses = listOf("10.0.0.5:60900"),
            )
        MacPeerStore(file).save(peer)

        val overridden = MacPeerStore(file, relayOverride = { "https://pinned-relay.example/" }).load()

        assertEquals("https://pinned-relay.example/", overridden?.relayUrl)
        assertEquals("the override is a hint, not a new credential", peer.nodeId, overridden?.nodeId)
        assertEquals(peer.directAddresses, overridden?.directAddresses)
    }

    @Test
    fun noOverrideKeepsTheRelayFromTheTicket() {
        val (store, _) = storeAt()
        store.save(MacPeer(nodeId = "a".repeat(NODE_ID_HEX_CHARS), relayUrl = "https://ticket-relay.example/"))

        assertEquals("https://ticket-relay.example/", store.load()?.relayUrl)
    }

    @Test
    fun anOverrideDoesNotInventAPeerBeforePairing() {
        val file = File(temporaryFolder.root, "mac-peer.json")

        assertNull(MacPeerStore(file, relayOverride = { "https://pinned-relay.example/" }).load())
    }

    @Test
    fun reportsNoPeerWhenTheRecordIsUnreadable() {
        val (store, file) = storeAt()
        file.writeText("{ not json")

        assertNull(store.load())
    }

    private companion object {
        const val NODE_ID_HEX_CHARS = 64
    }
}
