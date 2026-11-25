// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.BufferedReader

/** What the orchestrator reports about its ability to serve a turn right now. */
enum class Readiness {
    /** `GET /health/ready` returned 200: the Mac is up and holds its key. */
    Ready,

    /** The Mac answered `503 orchestrator_locked`: it needs the session key delivered. */
    Locked,

    /** The Mac could not be reached, or is up but not locked-and-not-ready (model down). */
    Unavailable,
}

/** What `POST /v1/unlock` came back with. */
enum class UnlockResult {
    /** A 200: the Mac is unlocked with the key it was given. */
    Unlocked,

    /**
     * A `409 key_mismatch`: the Mac holds data sealed under a different key and stays locked.
     * Offering the same key again cannot succeed, so callers stop retrying it.
     */
    KeyMismatch,

    /** Any other answer, or no answer (transport fault, unpaired, another status). */
    Failed,
}

/** Delivers the store key to the orchestrator's peer unlock path over the iroh tunnel. */
interface StoreUnlockClient {
    /** Probe `GET /health/ready` and classify the answer. */
    suspend fun readiness(): Readiness

    /**
     * `POST /v1/unlock` with the base64 session key. This bumps the Mac's sync epoch
     * (panic.py) on a 200, so callers deliver only after [readiness] reports
     * [Readiness.Locked].
     */
    suspend fun unlock(keyB64: String): UnlockResult
}

/**
 * The production [StoreUnlockClient]: it dials the paired Mac over the same iroh passthrough
 * the chat, models, and tool-policy clients use (via [SidecarDataPlane]) and speaks the two
 * endpoints of the unlock path. The peer is re-read per call, the same reason
 * `SidecarHealthProbe` does: this client outlives the trip to the pairing screen.
 *
 * @property connector opens one duplex connection to the local sidecar per call.
 * @property ioDispatcher the dispatcher the blocking socket work runs on.
 * @property json the codec for the control frames and the request body.
 * @property macPeer reads the currently paired Mac, or null when this phone is unpaired.
 */
class TunnelingStoreUnlockClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
    private val macPeer: () -> MacPeer?,
) : StoreUnlockClient {
    override suspend fun readiness(): Readiness =
        withContext(ioDispatcher) {
            val peer = macPeer() ?: return@withContext Readiness.Unavailable
            runCatching { probeReadiness(peer) }
                .onFailure { if (it is CancellationException) throw it }
                .getOrDefault(Readiness.Unavailable)
        }

    override suspend fun unlock(keyB64: String): UnlockResult =
        withContext(ioDispatcher) {
            val peer = macPeer() ?: return@withContext UnlockResult.Failed
            val body = json.encodeToString(UnlockBody.serializer(), UnlockBody(keyB64))
            runCatching { postUnlock(peer, body) }
                .onFailure { if (it is CancellationException) throw it }
                .getOrDefault(UnlockResult.Failed)
        }

    private suspend fun probeReadiness(peer: MacPeer): Readiness {
        connector.open().use { connection ->
            val reader = connection.input.bufferedReader()
            val output = connection.output
            SidecarDataPlane(peer, json).handshake(reader, output)
            output.write(SidecarDataPlane.get(HEALTH_READY).toByteArray())
            output.flush()

            val code = readStatus(reader) ?: return Readiness.Unavailable
            val rest = reader.readText()
            return when {
                code in HTTP_OK_MIN..HTTP_OK_MAX -> Readiness.Ready
                code == HTTP_LOCKED && rest.contains(LOCKED_CODE) -> Readiness.Locked
                else -> Readiness.Unavailable
            }
        }
    }

    private suspend fun postUnlock(
        peer: MacPeer,
        body: String,
    ): UnlockResult {
        connector.open().use { connection ->
            val reader = connection.input.bufferedReader()
            val output = connection.output
            SidecarDataPlane(peer, json).handshake(reader, output)
            output.write(SidecarDataPlane.post(UNLOCK_PATH, body).toByteArray())
            output.flush()
            val head = readHead(reader) ?: return UnlockResult.Failed
            return when {
                head.code in HTTP_OK_MIN..HTTP_OK_MAX -> UnlockResult.Unlocked
                head.code == HTTP_CONFLICT && isKeyMismatch(readBoundedBody(reader, head.contentLength)) ->
                    UnlockResult.KeyMismatch
                else -> UnlockResult.Failed
            }
        }
    }

    /** True when [body] is the error envelope whose `error.code` is `key_mismatch`. */
    private fun isKeyMismatch(body: String): Boolean =
        runCatching {
            val code = json.parseToJsonElement(body).jsonObject["error"]?.jsonObject?.get("code")
            code?.jsonPrimitive?.contentOrNull == KEY_MISMATCH_CODE
        }.getOrDefault(false)

    /**
     * Read at most [MAX_BODY_CHARS] of the body. A declared length is honored so a keep-alive
     * connection is not waited on until it closes; without one, read to the end of the stream.
     */
    private fun readBoundedBody(
        reader: BufferedReader,
        contentLength: Int?,
    ): String {
        val limit = (contentLength ?: MAX_BODY_CHARS).coerceIn(0, MAX_BODY_CHARS)
        val buffer = CharArray(limit)
        var read = 0
        while (read < limit) {
            val n = reader.read(buffer, read, limit - read)
            if (n < 0) break
            read += n
        }
        return String(buffer, 0, read)
    }

    private class Head(val code: Int, val contentLength: Int?)

    /** Read the status line and the headers, returning the status code and declared length. */
    private fun readHead(reader: BufferedReader): Head? {
        val code = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull()
        var length: Int? = null
        do {
            val header = reader.readLine()
            if (header != null && header.startsWith(CONTENT_LENGTH, ignoreCase = true)) {
                length = header.substringAfter(':').trim().toIntOrNull()
            }
        } while (!header.isNullOrEmpty())
        return code?.let { Head(it, length) }
    }

    /** Read the status line, drain the headers, and return the status code (or null). */
    private fun readStatus(reader: BufferedReader): Int? = readHead(reader)?.code

    private companion object {
        const val HEALTH_READY = "/health/ready"
        const val UNLOCK_PATH = "/v1/unlock"
        const val LOCKED_CODE = "orchestrator_locked"
        const val HTTP_OK_MIN = 200
        const val HTTP_OK_MAX = 299
        const val HTTP_LOCKED = 503
        const val HTTP_CONFLICT = 409
        const val KEY_MISMATCH_CODE = "key_mismatch"
        const val CONTENT_LENGTH = "content-length:"
        const val MAX_BODY_CHARS = 4096
    }
}

@Serializable
private data class UnlockBody(val key: String)
