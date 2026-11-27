// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** What `POST /v1/rotate-key` came back with (api.md 9.3). */
sealed interface RotateResult {
    /** A 200: the Mac re-encrypted its store under the new key and now holds it. */
    data object Rotated : RotateResult

    /** `400 invalid_key`: a key was malformed or the two were equal. Nothing changed. */
    data object InvalidKey : RotateResult

    /** `409 encryption_disabled`: the Mac's store is not encrypted, so there is nothing to rotate. */
    data object EncryptionDisabled : RotateResult

    /** `409 key_mismatch`: the Mac does not hold the old key this phone offered. Nothing changed. */
    data object KeyMismatch : RotateResult

    /** `409 rotation_in_progress`: another rotation is running. Nothing changed by this request. */
    data object RotationInProgress : RotateResult

    /** `503 orchestrator_locked`: the Mac is locked. Nothing changed. */
    data object Locked : RotateResult

    /** `503 busy_retry`: the Mac could not quiesce in time. Nothing changed; try again. */
    data object BusyRetry : RotateResult

    /**
     * `500 rotation_failed`: the Mac rolled back and the old key still works.
     *
     * Arguments:
     *     detail: The Mac's message, which names the failing column. Null for any other
     *         unexpected answer (including a 409 with no known code).
     */
    data class Failed(val detail: String?) : RotateResult

    /** The request never left this phone (no peer, no sidecar), so the Mac cannot have acted. */
    data object NotSent : RotateResult

    /**
     * The request was written but no usable answer came back (a dropped link, a timeout). The
     * Mac may or may not have committed, so neither key may be thrown away.
     */
    data object Unknown : RotateResult
}

/** What `POST /v1/rotate-key/confirm` came back with. */
enum class ConfirmResult {
    /** A 200: the Mac holds this key and has deleted its old-key copy (idempotent). */
    Confirmed,

    /** `409 key_mismatch`: the Mac does not hold this key. The copy is untouched. */
    KeyMismatch,

    /** `409 rotation_in_progress`: retry shortly. */
    RotationInProgress,

    /** `503 orchestrator_locked`: the first unlock with the new key deletes the copy instead. */
    Locked,

    /** `500 copy_not_deleted`: the Mac could not remove `<store>.pre-rotation`; the owner must. */
    CopyNotDeleted,

    /** Any other answer, or none (transport fault, unpaired, an unknown code). Retryable. */
    Failed,
}

/** Rotates the Mac's store key over the iroh tunnel. */
interface StoreRotationClient {
    /**
     * `POST /v1/rotate-key`. The Mac may take up to about 30 s to drain before it rewrites.
     *
     * Arguments:
     *     oldKeyB64: The key the Mac holds now, standard-alphabet base64.
     *     newKeyB64: The key to seal everything under, standard-alphabet base64.
     */
    suspend fun rotate(
        oldKeyB64: String,
        newKeyB64: String,
    ): RotateResult

    /**
     * `POST /v1/rotate-key/confirm`: the phone promoted and backed up the new key, so the Mac may
     * delete its old-key copy of the database.
     *
     * Arguments:
     *     keyB64: The new key, standard-alphabet base64.
     */
    suspend fun confirm(keyB64: String): ConfirmResult
}

/**
 * The production [StoreRotationClient], dialed like [TunnelingStoreUnlockClient].
 *
 * The read is bounded by [readTimeoutMs] with a watchdog that closes the connection, since a
 * blocking socket read does not answer to coroutine cancellation. A request that was never
 * written is [RotateResult.NotSent]; one that was written but unanswered is [RotateResult.Unknown].
 *
 * @property connector opens one duplex connection to the local sidecar per call.
 * @property ioDispatcher the dispatcher the blocking socket work runs on.
 * @property json the codec for the control frames and the request body.
 * @property readTimeoutMs how long to wait for the Mac's answer: its drain (30 s) plus the rewrite.
 * @property macPeer reads the currently paired Mac, or null when this phone is unpaired.
 */
class TunnelingStoreRotationClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
    private val readTimeoutMs: Long = DEFAULT_READ_TIMEOUT_MS,
    private val macPeer: () -> MacPeer?,
) : StoreRotationClient {
    private class Reply(val code: Int?, val body: String)

    // What one exchange came to: an answer, a request that never left, or one that left unanswered.
    private sealed interface Attempt {
        data class Answered(val reply: Reply) : Attempt

        data object NotSent : Attempt

        data object Lost : Attempt
    }

    // Thrown out of the exchange when failing before anything was written.
    private class NotSentException(cause: Throwable) : Exception(cause)

    override suspend fun rotate(
        oldKeyB64: String,
        newKeyB64: String,
    ): RotateResult {
        val body = json.encodeToString(RotateBody.serializer(), RotateBody(oldKeyB64, newKeyB64))
        return when (val attempt = attempt(ROTATE_PATH, body)) {
            is Attempt.Answered -> mapRotate(attempt.reply)
            Attempt.NotSent -> RotateResult.NotSent
            Attempt.Lost -> RotateResult.Unknown
        }
    }

    override suspend fun confirm(keyB64: String): ConfirmResult {
        val body = json.encodeToString(ConfirmBody.serializer(), ConfirmBody(keyB64))
        return when (val attempt = attempt(CONFIRM_PATH, body)) {
            is Attempt.Answered -> mapConfirm(attempt.reply)
            Attempt.NotSent, Attempt.Lost -> ConfirmResult.Failed
        }
    }

    // Every failure but a cancel is a result, never a throw: callers fire this from a screen.
    @Suppress("TooGenericExceptionCaught") // a transport fault of any kind means "no answer"
    private suspend fun attempt(
        path: String,
        body: String,
    ): Attempt {
        val peer = macPeer() ?: return Attempt.NotSent
        return try {
            Attempt.Answered(exchange(peer, path, body))
        } catch (e: CancellationException) {
            throw e
        } catch (_: NotSentException) {
            Attempt.NotSent
        } catch (_: Exception) {
            Attempt.Lost
        }
    }

    @Suppress("TooGenericExceptionCaught") // opening or handshaking failed: nothing was written
    private suspend fun exchange(
        peer: MacPeer,
        path: String,
        body: String,
    ): Reply =
        withContext(ioDispatcher) {
            val connection =
                try {
                    connector.open()
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    throw NotSentException(e)
                }
            coroutineScope {
                val watchdog =
                    launch {
                        delay(readTimeoutMs)
                        connection.close()
                    }
                try {
                    connection.use {
                        val reader = connection.input.bufferedReader()
                        val output = connection.output
                        try {
                            SidecarDataPlane(peer, json).handshake(reader, output)
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            throw NotSentException(e)
                        }
                        output.write(SidecarDataPlane.post(path, body).toByteArray())
                        output.flush()
                        val head = readHead(reader)
                        Reply(head?.code, head?.let { readBoundedBody(reader, it.contentLength) }.orEmpty())
                    }
                } finally {
                    watchdog.cancel()
                }
            }
        }

    private fun errorField(
        body: String,
        field: String,
    ): String? =
        runCatching { json.parseToJsonElement(body).jsonObject["error"]?.jsonObject?.get(field) }
            .getOrNull()
            ?.let { runCatching { it.jsonPrimitive.contentOrNull }.getOrNull() }

    private fun mapRotate(reply: Reply): RotateResult {
        val code = reply.code
        return when {
            code == null -> RotateResult.Unknown
            code in HTTP_OK_MIN..HTTP_OK_MAX -> RotateResult.Rotated
            else -> mapRotateError(code, reply.body)
        }
    }

    private fun mapRotateError(
        code: Int,
        body: String,
    ): RotateResult =
        when (errorField(body, "code")) {
            "invalid_key" -> if (code == HTTP_BAD_REQUEST) RotateResult.InvalidKey else RotateResult.Failed(null)
            "encryption_disabled" -> RotateResult.EncryptionDisabled
            "key_mismatch" -> if (code == HTTP_CONFLICT) RotateResult.KeyMismatch else RotateResult.Failed(null)
            "rotation_in_progress" -> RotateResult.RotationInProgress
            "orchestrator_locked" -> RotateResult.Locked
            "busy_retry" -> RotateResult.BusyRetry
            "rotation_failed" -> RotateResult.Failed(errorField(body, "message"))
            else -> RotateResult.Failed(null)
        }

    private fun mapConfirm(reply: Reply): ConfirmResult {
        val code = reply.code
        return when {
            code == null -> ConfirmResult.Failed
            code in HTTP_OK_MIN..HTTP_OK_MAX -> ConfirmResult.Confirmed
            else ->
                when (errorField(reply.body, "code")) {
                    "key_mismatch" -> ConfirmResult.KeyMismatch
                    "rotation_in_progress" -> ConfirmResult.RotationInProgress
                    "orchestrator_locked" -> ConfirmResult.Locked
                    "copy_not_deleted" -> ConfirmResult.CopyNotDeleted
                    else -> ConfirmResult.Failed
                }
        }
    }

    companion object {
        /** The Mac drains for up to 30 s before it rewrites, so the read waits a little over twice that. */
        const val DEFAULT_READ_TIMEOUT_MS = 65_000L
        private const val ROTATE_PATH = "/v1/rotate-key"
        private const val CONFIRM_PATH = "/v1/rotate-key/confirm"
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299
        private const val HTTP_BAD_REQUEST = 400
        private const val HTTP_CONFLICT = 409
    }
}

@Serializable
private data class RotateBody(
    @kotlinx.serialization.SerialName("old_key") val oldKey: String,
    @kotlinx.serialization.SerialName("new_key") val newKey: String,
) {
    // The keys must never reach a log through a data class toString.
    override fun toString(): String = "RotateBody(<redacted>)"
}

@Serializable
private data class ConfirmBody(val key: String) {
    override fun toString(): String = "ConfirmBody(<redacted>)"
}
