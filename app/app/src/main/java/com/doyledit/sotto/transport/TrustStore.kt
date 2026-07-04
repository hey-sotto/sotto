// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * The app-side view of the local trust store (docs/specs/transport.md section 5): the
 * source of the Mac NodeId this phone dials. On the dialer the trust store records which
 * Mac(s) it trusts, set once at pairing time, so the dialed NodeId is read from here
 * rather than entered by hand.
 *
 * Callers depend only on this interface. The real implementation reads
 * `filesDir/trust.json`; tests supply a lambda or a [JsonTrustStore] over a canned
 * document.
 */
fun interface TrustStore {
    /**
     * The NodeId of the trusted Mac to dial, or `null` when the app has no live trusted
     * peer yet (unpaired, or every peer revoked).
     */
    fun dialedNodeId(): String?
}

/**
 * A [TrustStore] backed by a parsed `trust.json` document (docs/specs/transport.md
 * section 5.1). It dials the single live (non-revoked) trusted peer; in SOTTO's
 * two-device model the phone trusts exactly one Mac, and a revoked entry is skipped so a
 * re-pair supersedes it cleanly.
 */
class JsonTrustStore(
    private val document: TrustStoreDocument,
) : TrustStore {
    override fun dialedNodeId(): String? = document.peers.firstOrNull { !it.revoked }?.nodeId

    companion object {
        private val json = Json { ignoreUnknownKeys = true }

        /**
         * Parses raw `trust.json` text into a [JsonTrustStore].
         *
         * @param raw the trust-store file contents.
         * @return a [JsonTrustStore] over the decoded document.
         */
        fun parse(raw: String): JsonTrustStore {
            val document = json.decodeFromString(TrustStoreDocument.serializer(), raw)
            return JsonTrustStore(document)
        }
    }
}

/**
 * The `trust.json` document shape (docs/specs/transport.md section 5.1). Only the fields
 * the dialer acts on are modelled; the decoder ignores the rest.
 */
@Serializable
data class TrustStoreDocument(
    val version: Int = 1,
    val peers: List<TrustedPeer> = emptyList(),
)

/** One trusted peer entry. `revoked` gates whether the peer is still dialable. */
@Serializable
data class TrustedPeer(
    @SerialName("node_id") val nodeId: String,
    val label: String = "",
    val role: String = "",
    val revoked: Boolean = false,
)
