// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.ByteArrayOutputStream

/**
 * Decodes a base32 pairing ticket (transport spec 4.4) into the [MacPeer] it
 * describes: the Mac's NodeId plus the relay and direct-address hints the phone
 * needs to dial it after pairing (spec 6.3). The wire form is the same
 * `BASE32_NOPAD` of the ticket JSON the sidecar emits from `pair.offer`.
 */
object PairingTicket {
    private val json = Json { ignoreUnknownKeys = true }
    private const val ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    private const val BITS_PER_CHAR = 5
    private const val BITS_PER_BYTE = 8
    private const val BYTE_MASK = 0xFF

    /**
     * Decode an encoded ticket into the Mac peer it names.
     *
     * @param encoded the base32 (no padding) ticket string from the Mac.
     * @return the [MacPeer] to dial and pair with.
     * @throws IllegalArgumentException if the ticket is not valid base32 JSON.
     */
    fun decode(encoded: String): MacPeer {
        val payload = base32Decode(encoded).decodeToString()
        val ticket = json.decodeFromString(TicketPayload.serializer(), payload)
        return MacPeer(
            nodeId = ticket.nodeId,
            relayUrl = ticket.relayUrl,
            directAddresses = ticket.directAddresses,
        )
    }

    private fun base32Decode(input: String): ByteArray {
        val clean = input.trim().uppercase().trimEnd('=')
        val out = ByteArrayOutputStream(clean.length * BITS_PER_CHAR / BITS_PER_BYTE)
        var buffer = 0
        var bits = 0
        for (character in clean) {
            val value = ALPHABET.indexOf(character)
            require(value >= 0) { "invalid base32 character: $character" }
            buffer = (buffer shl BITS_PER_CHAR) or value
            bits += BITS_PER_CHAR
            if (bits >= BITS_PER_BYTE) {
                bits -= BITS_PER_BYTE
                out.write((buffer ushr bits) and BYTE_MASK)
            }
        }
        return out.toByteArray()
    }
}

@Serializable
private data class TicketPayload(
    @SerialName("node_id") val nodeId: String,
    @SerialName("relay_url") val relayUrl: String? = null,
    @SerialName("direct_addresses") val directAddresses: List<String> = emptyList(),
)
