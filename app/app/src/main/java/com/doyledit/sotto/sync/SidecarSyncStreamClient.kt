// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarErrorCode
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.OutputStream

/** A sync stream the sidecar refused to open. */
class SyncStreamException(
    message: String,
    /** The sidecar's fixed `error.code` (transport.md 2.4), or null when it gave none. Never text. */
    val code: String? = null,
) : Exception(message)

/**
 * The dialer half of the sync stream (docs/specs/sync.md section 2, transport spec 2.6). It
 * opens one connection to the in-process sidecar, greets it (which is how the phone learns
 * its own iroh endpoint id, the `device_id` and last-write-wins tiebreaker of section 4),
 * then asks for a `tunnel.open` to the paired Mac on the [SYNC_ALPN] protocol. On `ok` the
 * connection flips to raw passthrough and becomes the session's [FramedSyncStream].
 *
 * `tunnel.open` is used rather than `control.open` because the sidecar pins `control.open`
 * to the tool-control ALPN and ignores the `alpn` param, while `tunnel.open` dials the ALPN
 * it is given. The Mac end of that ALPN (the sidecar acceptor that hands a `sotto/sync/1`
 * stream to the orchestrator's `SyncSession`) is the remaining leg of epic #280; until it
 * lands the dial is refused, the engine backs off, and the phone stays offline-first on its
 * mirror, which is exactly the behavior sync.md section 10 step 1 prescribes.
 *
 * Arguments:
 *     connector: Opens fresh duplex connections to the sidecar control socket.
 *     macPeer: Resolves the paired Mac per dial, or null when the phone has not paired.
 *     onDeviceId: Called with this phone's endpoint id on every successful greet, so a local
 *         write authored later can be stamped with the real last-write-wins tiebreaker
 *         instead of leaving it to the session (section 4).
 *     ioDispatcher: The dispatcher the blocking control-RPC IO runs on.
 *     json: The NDJSON codec for the control request and reply lines.
 */
class SidecarSyncStreamClient(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val onDeviceId: (String) -> Unit = {},
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) : SyncStreamOpener {
    override suspend fun open(): SyncStream {
        val peer =
            macPeer() ?: throw SyncStreamException(
                "no Mac is paired, so there is nothing to sync with",
                SidecarErrorCode.NOT_PAIRED,
            )
        val connection = connector.open()
        // Every failure past this point must close the connection. The engine re-dials on a
        // backoff forever, so a refused handshake that leaked its socket would leak one file
        // descriptor per retry for as long as the Mac is unreachable.
        // Deliberately generic: the close must happen whatever the handshake threw (a refusal,
        // an IO fault, a cancellation), and the throw is rethrown untouched.
        @Suppress("TooGenericExceptionCaught")
        try {
            val deviceId =
                withContext(ioDispatcher) { connection.closeOnCancel { handshake(connection, peer) } }
            onDeviceId(deviceId)
            return FramedSyncStream(deviceId, connection, ioDispatcher, json)
        } catch (failure: Throwable) {
            runCatching { connection.close() }
            throw failure
        }
    }

    private fun handshake(
        connection: DuplexStream,
        peer: MacPeer,
    ): String {
        val hello = request(connection.output, connection.input, helloRequest())
        val reported = hello["node_id"]?.jsonPrimitive?.content.orEmpty()
        if (reported.isEmpty()) {
            throw SyncStreamException("the sidecar did not report this phone's endpoint id")
        }
        request(connection.output, connection.input, tunnelRequest(peer))
        return reported
    }

    /** Write one NDJSON control request and return its `result`, throwing on a refusal. */
    private fun request(
        output: OutputStream,
        input: InputStream,
        body: JsonObject,
    ): JsonObject {
        output.write((json.encodeToString(JsonObject.serializer(), body) + "\n").toByteArray())
        output.flush()
        // Read the reply byte by byte: a BufferedReader would read ahead and swallow the
        // first framed sync message, leaving the raw stream off its length prefix.
        val line = readNdjsonLine(input) ?: throw SyncStreamException("the sidecar closed during the handshake")
        val response = json.parseToJsonElement(line).jsonObject
        if (response["ok"]?.jsonPrimitive?.booleanOrNull != true) {
            val message = response["error"]?.jsonObject?.get("message")?.jsonPrimitive?.content
            val code = response["error"]?.jsonObject?.get("code")?.jsonPrimitive?.content
            throw SyncStreamException(message ?: "the sidecar refused the sync stream", code)
        }
        return response["result"]?.jsonObject ?: JsonObject(emptyMap())
    }

    private fun readNdjsonLine(input: InputStream): String? {
        val buffer = ByteArrayOutputStream()
        var b = input.read()
        while (b >= 0 && b != '\n'.code) {
            buffer.write(b)
            b = input.read()
        }
        return if (b < 0 && buffer.size() == 0) null else buffer.toString(Charsets.UTF_8.name())
    }

    private fun helloRequest() =
        buildJsonObject {
            put("id", "1")
            put("method", "hello")
            putJsonObject("params") {
                put("client", "android-app")
                put("client_version", CLIENT_VERSION)
                put("protocol_min", PROTOCOL_VERSION)
                put("protocol_max", PROTOCOL_VERSION)
            }
        }

    private fun tunnelRequest(peer: MacPeer) =
        buildJsonObject {
            put("id", "2")
            put("method", "tunnel.open")
            putJsonObject("params") {
                put("node_id", peer.nodeId)
                put("alpn", SYNC_ALPN)
                if (peer.relayUrl != null || peer.directAddresses.isNotEmpty()) {
                    putJsonObject("node_addr") {
                        put("node_id", peer.nodeId)
                        peer.relayUrl?.let { put("relay_url", it) }
                        putJsonArray("direct_addresses") { peer.directAddresses.forEach { add(it) } }
                    }
                }
            }
        }

    private companion object {
        const val CLIENT_VERSION = "0.3.1"
        const val PROTOCOL_VERSION = 1
    }
}
