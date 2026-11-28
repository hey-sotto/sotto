// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import java.io.ByteArrayOutputStream
import java.io.InputStream

/** A control stream that has been opened to a peer, plus the direct-path flag. */
data class ControlStreamOpened(
    val stream: ControlStream,
    val direct: Boolean,
)

/**
 * The dialer half of the tool-control stream (docs/specs/tools.md section 3.1, transport
 * spec 2.2). It opens one local-socket connection to the in-process sidecar, sends a
 * `control.open` NDJSON request naming the trusted Mac to dial on the `sotto/ctrl/1` ALPN,
 * and on `ok` flips that connection to raw passthrough of the peer's control frames, exactly
 * as `tunnel.open` flips a data connection (mirroring [com.doyledit.sotto.transport] pairing
 * and tunnel clients). The returned [ControlStream] then carries length-prefixed
 * [ControlMessage]s verbatim to and from the Mac.
 *
 * The companion listener-side sidecar method (`control.open` dialing plus the passthrough
 * pump that consumes the accepted iroh control stream) ships with the shared sidecar change
 * that #211 left unbuilt; this client is its phone-side counterpart and depends only on the
 * [SidecarConnector] seam, so it is exercised in unit tests against an in-memory connection.
 *
 * Arguments:
 *     connector: Opens fresh duplex connections to the sidecar control socket.
 *     ioDispatcher: The dispatcher the blocking control-RPC IO runs on.
 *     json: The NDJSON codec for the control-RPC request and reply line.
 */
class SidecarControlStreamClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) {
    /**
     * Open a control stream to the trusted [nodeId]. Sends `control.open`, then, on `ok`,
     * hands back the connection as a framed [ControlStream].
     *
     * Arguments:
     *     nodeId: The Mac NodeId to dial.
     *
     * Returns:
     *     The opened [ControlStreamOpened], carrying the framed stream and the direct flag.
     * @throws ControlStreamException if the sidecar rejects the open.
     */
    @Suppress("TooGenericExceptionCaught") // closes on any failure, then rethrows untouched
    suspend fun open(nodeId: String): ControlStreamOpened {
        val connection = connector.open()
        val result =
            try {
                withContext(ioDispatcher) { connection.closeOnCancel { controlOpen(connection, nodeId) } }
            } catch (failure: Throwable) {
                // A failed or cancelled dial must not leak the socket.
                runCatching { connection.close() }
                throw failure
            }
        val direct = result["direct"]?.jsonPrimitive?.booleanOrNull ?: false
        return ControlStreamOpened(FramedControlStream(connection, ioDispatcher), direct)
    }

    private fun controlOpen(
        connection: DuplexStream,
        nodeId: String,
    ): JsonObject {
        val request =
            buildJsonObject {
                put("id", "1")
                put("method", "control.open")
                put(
                    "params",
                    buildJsonObject {
                        put("node_id", nodeId)
                        put("alpn", CTRL_ALPN)
                    },
                )
            }
        connection.output.write((json.encodeToString(JsonObject.serializer(), request) + "\n").toByteArray())
        connection.output.flush()
        // Read exactly the NDJSON reply line byte by byte: a BufferedReader would read
        // ahead and swallow the first raw control frame that follows the newline, so the
        // raw stream must stay positioned at the frame's length prefix for passthrough.
        val line =
            readNdjsonLine(connection.input)
                ?: throw ControlStreamException("sidecar closed the connection during control.open")
        return parseResult(line)
    }

    /**
     * Read one newline-terminated NDJSON line from [input] without reading past the newline,
     * so the raw stream is left at the first control frame. Returns null at a clean EOF
     * before any byte, or the line (newline stripped) otherwise.
     */
    private fun readNdjsonLine(input: InputStream): String? {
        val buffer = ByteArrayOutputStream()
        var b = input.read()
        while (b >= 0 && b != '\n'.code) {
            buffer.write(b)
            b = input.read()
        }
        return if (b < 0 && buffer.size() == 0) null else buffer.toString(Charsets.UTF_8.name())
    }

    private fun parseResult(line: String): JsonObject {
        val response = json.parseToJsonElement(line).jsonObject
        val ok = response["ok"]?.jsonPrimitive?.booleanOrNull ?: false
        if (!ok) {
            val error = response["error"]?.jsonObject
            val message = error?.get("message")?.jsonPrimitive?.content
            throw ControlStreamException(message ?: "control.open failed", error?.get("code")?.jsonPrimitive?.content)
        }
        return response["result"]?.jsonObject ?: JsonObject(emptyMap())
    }

    companion object {
        /** The tool-control ALPN both peers present (sidecar `CTRL_ALPN`). */
        const val CTRL_ALPN: String = "sotto/ctrl/1"
    }
}

/** A control-stream open the sidecar rejected. */
class ControlStreamException(
    message: String,
    /** The sidecar's fixed `error.code` (transport.md 2.4), or null when it gave none. Never text. */
    val code: String? = null,
) : Exception(message)
