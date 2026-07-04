// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [JsonTrustStore], which reads the dialed Mac NodeId out of the local
 * trust store file (docs/specs/transport.md section 5). This is the app-side "no manual
 * address entry" guarantee of issue #138: the NodeId to dial comes from persisted trust,
 * the credential set at pairing time, not from anything the user types.
 */
class TrustStoreTest {
    private val macNodeId = "d75a3f0e2764843cf230ae041398e141bab711e4cd79d139ae44fc584a6bf4e0"
    private val staleNodeId = "a91c00000000000000000000000000000000000000000000000000000000007f"

    @Test
    fun readsTheTrustedMacNodeIdFromTheStoreDocument() {
        val raw =
            """
            {
              "version": 1,
              "peers": [
                {
                  "node_id": "$macNodeId",
                  "label": "Home Mac mini",
                  "role": "listener",
                  "added_at": 1782931200,
                  "added_via": "pair-sas-v1",
                  "revoked": false,
                  "revoked_at": null
                }
              ]
            }
            """.trimIndent()

        assertEquals(macNodeId, JsonTrustStore.parse(raw).dialedNodeId())
    }

    @Test
    fun skipsRevokedPeersAndDialsTheLiveOne() {
        val raw =
            """
            {
              "version": 1,
              "peers": [
                {"node_id": "$staleNodeId", "role": "listener", "revoked": true, "revoked_at": 1782931300},
                {"node_id": "$macNodeId", "role": "listener", "revoked": false, "revoked_at": null}
              ]
            }
            """.trimIndent()

        assertEquals(macNodeId, JsonTrustStore.parse(raw).dialedNodeId())
    }

    @Test
    fun reportsNoTrustedMacWhenTheStoreIsEmptyOrAllRevoked() {
        assertNull(JsonTrustStore.parse("""{"version":1,"peers":[]}""").dialedNodeId())

        val allRevoked =
            """{"version":1,"peers":[{"node_id":"$staleNodeId","role":"listener","revoked":true}]}"""
        assertNull(JsonTrustStore.parse(allRevoked).dialedNodeId())
    }
}
