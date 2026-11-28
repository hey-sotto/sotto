// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import com.doyledit.sotto.transport.useConnection
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import java.io.BufferedReader

/** A decoded HTTP reply from the Mac: the status code and the full (de-chunked) body. */
internal data class SidecarResponse(val code: Int, val body: String) {
    /** True for a 2xx status. */
    val ok: Boolean get() = code in HTTP_OK_MIN..HTTP_OK_MAX

    /**
     * False when no status line came back at all ([NO_STATUS]): the tunnel closed before the Mac
     * answered, so nothing it said can be read as a refusal.
     */
    val answered: Boolean get() = code != NO_STATUS

    companion object {
        /** The [code] of a reply that carried no status line. */
        const val NO_STATUS = -1
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299
    }
}

/**
 * One plain (non-streamed) HTTP request/response over the iroh sidecar tunnel, the same
 * transport [TunnelingChatCompletionsClient] uses. Per call it opens one duplex
 * connection to the local sidecar, performs the `hello` and `tunnel.open` control
 * handshake through the shared [SidecarDataPlane] (transport.md 2.2/2.5) to dial [macPeer],
 * writes the request [SidecarDataPlane] frames over the now-raw passthrough, and reads the
 * buffered response. Callers send `Connection: close`, so the body is read to end-of-stream;
 * a chunked body is de-chunked.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per exchange.
 *     macPeer: The paired Mac to dial (its NodeId and optional address).
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake frames.
 *     linkEvents: Where each request's outcome goes (issue #464): a failed request is a DATA
 *         failure (folded into streaks), a reply is an ok (rate limited by the collapser). A
 *         5xx counts as a failure, any other answered status as ok, since the link worked.
 */
internal class SidecarHttpExchange(
    private val connector: SidecarConnector,
    macPeer: MacPeer,
    private val ioDispatcher: CoroutineDispatcher,
    json: Json,
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) {
    private val dataPlane = SidecarDataPlane(macPeer, json)

    /**
     * Sends one request and returns the decoded response.
     *
     * @param method the HTTP method (GET, POST, PATCH, DELETE).
     * @param path the request target, e.g. `/v1/chats`.
     * @param body the JSON request body, or null for a bodiless request.
     * @param headers extra request headers, such as the routing ids.
     * @return the status and body.
     */
    suspend fun send(
        method: String,
        path: String,
        body: String?,
        headers: Map<String, String> = emptyMap(),
    ): SidecarResponse {
        val response =
            try {
                withContext(ioDispatcher) {
                    connector.useConnection { connection ->
                        val reader = connection.input.bufferedReader()
                        val output = connection.output
                        dataPlane.handshake(reader, output)
                        output.write(SidecarDataPlane.request(method, path, body, headers).toByteArray())
                        output.flush()
                        readResponse(reader)
                    }
                }
            } catch (failure: CancellationException) {
                throw failure
            } catch (
                @Suppress("TooGenericExceptionCaught") failure: Exception,
            ) {
                linkEvents.failure(failure)
                throw failure
            }
        record(response)
        return response
    }

    private fun record(response: SidecarResponse) {
        when {
            !response.answered -> linkEvents.failure(LinkFailure.DROPPED)
            response.code >= HTTP_SERVER_ERROR -> linkEvents.failure(LinkFailure.HTTP_STATUS, response.code)
            else -> linkEvents.ok()
        }
    }

    private fun readResponse(reader: BufferedReader): SidecarResponse {
        val code = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull() ?: SidecarResponse.NO_STATUS
        var chunked = false
        while (true) {
            val header = reader.readLine()
            if (header.isNullOrEmpty()) break
            if (header.lowercase().let { it.startsWith("transfer-encoding:") && it.contains("chunked") }) {
                chunked = true
            }
        }
        if (code == HTTP_NO_CONTENT) return SidecarResponse(code, "")
        val raw = reader.readText()
        return SidecarResponse(code, if (chunked) dechunk(raw) else raw)
    }

    /** Strip HTTP chunked-transfer framing, keeping only the concatenated chunk data. */
    private fun dechunk(raw: String): String {
        val parts = raw.split("\r\n")
        val body = StringBuilder()
        var i = 0
        while (i + 1 < parts.size) {
            val size = parts[i].trim().toIntOrNull(HEX)
            if (size == null || size == 0) break
            body.append(parts[i + 1])
            i += 2
        }
        return body.toString()
    }

    private companion object {
        const val HTTP_NO_CONTENT = 204
        const val HTTP_SERVER_ERROR = 500
        const val HEX = 16
    }
}
