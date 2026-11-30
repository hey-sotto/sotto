// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

/**
 * One NDJSON control request per sidecar connection (docs/specs/transport.md section 2.2:
 * control RPC and data never interleave on one connection). Shared by the control clients that
 * speak plain request/response, so the wire framing is written once.
 *
 * Arguments:
 *     connector: Opens the local sidecar control socket.
 *     json: The codec, configured to ignore unknown fields.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 */
internal class SidecarRpc(
    private val connector: SidecarConnector,
    private val json: Json,
    private val ioDispatcher: CoroutineDispatcher,
) {
    /**
     * Send one control request and return its result.
     *
     * Arguments:
     *     method: The control method, for example `trust.revoke`.
     *     params: The method's params object.
     *     onError: Builds the exception thrown when the sidecar answers with an error or hangs up.
     * Returns:
     *     The `result` object, which is empty for a method that returns nothing.
     */
    suspend fun call(
        method: String,
        params: JsonObject,
        onError: (String) -> Exception,
    ): JsonObject = callCoded(method, params) { message, _ -> onError(message) }

    /**
     * Like [call], but the error builder also receives the sidecar's `error.code` (null when the
     * sidecar hung up or sent none), so a caller can tell failures apart by code, never by message.
     */
    suspend fun callCoded(
        method: String,
        params: JsonObject,
        onError: (message: String, code: String?) -> Exception,
    ): JsonObject =
        withContext(ioDispatcher) {
            connector.useConnection { connection ->
                val request =
                    buildJsonObject {
                        put("id", "1")
                        put("method", method)
                        put("params", params)
                    }
                connection.output.write((json.encodeToString(JsonObject.serializer(), request) + "\n").toByteArray())
                connection.output.flush()
                val line =
                    connection.input.bufferedReader().readLine()
                        ?: throw onError("sidecar closed the connection during $method", null)
                val response = json.parseToJsonElement(line).jsonObject
                val ok = response["ok"]?.jsonPrimitive?.booleanOrNull ?: false
                if (!ok) {
                    val error = response["error"]?.jsonObject
                    val message = error?.get("message")?.jsonPrimitive?.content
                    val code = error?.get("code")?.jsonPrimitive?.content
                    throw onError(message ?: "$method failed", code)
                }
                response["result"]?.jsonObject ?: JsonObject(emptyMap())
            }
        }
}
