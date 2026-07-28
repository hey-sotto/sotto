// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [parseConnectionSettings], the pure validation of the connection
 * settings that bind the app to the Mac's iroh node address (docs/specs/transport.md
 * sections 2.5 and 3, docs/specs/config-and-secrets.md section 9). The parse function
 * is the single gate through which raw setup input becomes a usable
 * [ConnectionSettings], so these cases pin the field rules the setup screen relies on.
 */
class ConnectionSettingsTest {
    private val nodeId = "2764843cf230ae041398e141bab711e4cd79d139ae44fc584a6bf4e508505bce"

    private fun valid(result: ConnectionSettingsResult): ConnectionSettings {
        assertTrue("expected Valid but was $result", result is ConnectionSettingsResult.Valid)
        return (result as ConnectionSettingsResult.Valid).settings
    }

    private fun errors(result: ConnectionSettingsResult): Set<SettingsError> {
        assertTrue("expected Invalid but was $result", result is ConnectionSettingsResult.Invalid)
        return (result as ConnectionSettingsResult.Invalid).errors
    }

    @Test
    fun defaultAlpnMatchesTheDataPlaneConstant() {
        assertEquals("sotto/data/1", ConnectionSettings.DEFAULT_ALPN)
    }

    @Test
    fun minimalInputFillsDefaultsAndTreatsBlankRelayAsDefault() {
        val fromDefault = valid(parseConnectionSettings(macNodeId = nodeId))
        assertEquals(nodeId, fromDefault.macNodeId)
        assertEquals(ConnectionSettings.DEFAULT_ALPN, fromDefault.alpn)
        assertNull("an omitted relay means the default n0 relays", fromDefault.relayUrl)

        val fromBlank = valid(parseConnectionSettings(macNodeId = nodeId, relayUrl = "   "))
        assertNull("a blank relay collapses to the default too", fromBlank.relayUrl)
    }

    @Test
    fun fullSettingsRoundTrip() {
        val settings =
            valid(
                parseConnectionSettings(
                    macNodeId = nodeId,
                    alpn = "sotto/data/2",
                    relayUrl = "https://relay.example.com",
                ),
            )
        assertEquals(nodeId, settings.macNodeId)
        assertEquals("sotto/data/2", settings.alpn)
        assertEquals("https://relay.example.com", settings.relayUrl)
    }

    @Test
    fun nodeIdIsTrimmedAndLowercased() {
        val settings = valid(parseConnectionSettings(macNodeId = "  ${nodeId.uppercase()}  "))
        assertEquals(nodeId, settings.macNodeId)
    }

    @Test
    fun blankAlpnIsRejected() {
        assertEquals(
            setOf(SettingsError.BLANK_ALPN),
            errors(parseConnectionSettings(macNodeId = nodeId, alpn = "   ")),
        )
    }

    @Test
    fun emptyNodeIdIsMissingNotMalformed() {
        assertEquals(
            setOf(SettingsError.MISSING_MAC_NODE_ID),
            errors(parseConnectionSettings(macNodeId = "   ")),
        )
    }

    @Test
    fun malformedNodeIdIsRejected() {
        assertEquals(
            "too short is malformed",
            setOf(SettingsError.MALFORMED_MAC_NODE_ID),
            errors(parseConnectionSettings(macNodeId = "d75a3f0e")),
        )
        assertEquals(
            "non-hex is malformed",
            setOf(SettingsError.MALFORMED_MAC_NODE_ID),
            errors(parseConnectionSettings(macNodeId = "g" + nodeId.drop(1))),
        )
    }

    @Test
    fun malformedRelayUrlIsRejected() {
        assertEquals(
            "a scheme-less host is not an http url",
            setOf(SettingsError.MALFORMED_RELAY_URL),
            errors(parseConnectionSettings(macNodeId = nodeId, relayUrl = "relay.example.com")),
        )
        assertEquals(
            "an embedded space is not a valid url",
            setOf(SettingsError.MALFORMED_RELAY_URL),
            errors(parseConnectionSettings(macNodeId = nodeId, relayUrl = "https://a b.example")),
        )
    }

    @Test
    fun relayOverrideAcceptsAnHttpUrlAndTrimsIt() {
        val result = parseRelayOverride("  https://relay.example.com  ")
        assertTrue("expected Valid but was $result", result is RelayOverrideResult.Valid)
        assertEquals("https://relay.example.com", (result as RelayOverrideResult.Valid).relayUrl)
    }

    @Test
    fun blankRelayOverrideMeansTheDefaultRelays() {
        val result = parseRelayOverride("   ")
        assertTrue("expected Valid but was $result", result is RelayOverrideResult.Valid)
        assertNull((result as RelayOverrideResult.Valid).relayUrl)
    }

    @Test
    fun relayOverrideRejectsANonHttpUrl() {
        assertTrue(parseRelayOverride("relay.example.com") is RelayOverrideResult.Invalid)
        assertTrue(parseRelayOverride("ftp://relay.example.com") is RelayOverrideResult.Invalid)
    }

    @Test
    fun everyFieldErrorAccumulates() {
        val result =
            parseConnectionSettings(
                macNodeId = "nope",
                alpn = "",
                relayUrl = "ftp://relay.example",
            )
        assertEquals(
            setOf(
                SettingsError.MALFORMED_MAC_NODE_ID,
                SettingsError.BLANK_ALPN,
                SettingsError.MALFORMED_RELAY_URL,
            ),
            errors(result),
        )
    }
}
