// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import com.doyledit.sotto.transport.useConnection
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.BufferedReader

/**
 * The production [ModelsClient]: it drives the mini's model-management surface
 * (docs/specs/api.md section 6.1) over the iroh transport, the same passthrough the
 * chat and tool-policy clients use.
 *
 * Per call it opens one duplex connection to the local sidecar and runs the shared
 * [SidecarDataPlane] handshake to dial the Mac by [macPeer], then writes an HTTP request
 * over the now-raw passthrough:
 *  - [catalog] and [setActive] read a plain JSON body (`Connection: close` bounds it).
 *  - [pull] streams `application/x-ndjson`, one backend progress object per line; chunk
 *    framing lines that are not JSON are skipped, mirroring the chat client's handling of
 *    HTTP/1.1 chunk-size lines.
 *
 * A non-2xx status or transport fault throws, which the picker's ViewModel catches to
 * surface a clean error; the picker then resyncs to the Mac's real state.
 *
 * @property connector opens one duplex connection to the local sidecar per call.
 * @property macPeer the paired Mac to dial (its NodeId and optional address hints).
 * @property ioDispatcher the dispatcher the blocking socket work runs on.
 * @property json the codec for the request and response bodies.
 */
class TunnelingModelsClient(
    private val connector: SidecarConnector,
    private val macPeer: MacPeer,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
) : ModelsClient {
    private val dataPlane = SidecarDataPlane(macPeer, json)

    override suspend fun catalog(): ModelCatalog =
        withContext(ioDispatcher) {
            request(SidecarDataPlane.get("/v1/models"), "the model catalog read") { body ->
                json.decodeFromString(ModelCatalog.serializer(), body)
            }
        }

    override suspend fun setActive(model: String): String =
        withContext(ioDispatcher) {
            val body = json.encodeToString(ActiveModelRequest.serializer(), ActiveModelRequest(model))
            request(SidecarDataPlane.post("/v1/models/active", body), "the active-model switch") { response ->
                json.decodeFromString(ActiveModelResponse.serializer(), response).active
            }
        }

    override fun pull(model: String): Flow<PullProgress> =
        flow {
            connector.useConnection { connection ->
                val reader = connection.input.bufferedReader()
                val output = connection.output
                dataPlane.handshake(reader, output)

                val body = json.encodeToString(ModelPullRequest.serializer(), ModelPullRequest(model))
                output.write(SidecarDataPlane.post("/v1/models/pull", body).toByteArray())
                output.flush()

                dataPlane.requireSuccess(reader, "the model pull")
                emitProgress(reader)
            }
        }.flowOn(ioDispatcher)

    /** Open a connection, handshake, send [httpRequest], and map its JSON body with [decode]. */
    private suspend fun <T> request(
        httpRequest: String,
        action: String,
        decode: (String) -> T,
    ): T =
        connector.useConnection { connection ->
            val reader = connection.input.bufferedReader()
            val output = connection.output
            dataPlane.handshake(reader, output)

            output.write(httpRequest.toByteArray())
            output.flush()

            dataPlane.requireSuccess(reader, action)
            decode(reader.readText().trim())
        }

    private suspend fun FlowCollector<PullProgress>.emitProgress(reader: BufferedReader) {
        while (true) {
            val line = reader.readLine() ?: return
            // Skip HTTP/1.1 chunk-size lines and blanks: only JSON progress objects parse.
            val progress = runCatching { json.decodeFromString(PullProgress.serializer(), line.trim()) }.getOrNull()
            if (progress != null) emit(progress)
        }
    }
}

@Serializable
private data class ActiveModelRequest(val model: String)

@Serializable
private data class ActiveModelResponse(val active: String)

@Serializable
private data class ModelPullRequest(val model: String)
